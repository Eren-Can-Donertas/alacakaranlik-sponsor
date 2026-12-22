"""Gizlilik ve yalıtım: demo ağı, demo/gerçek ayrımı, veri yolları, şifrelerin hiçbir dosyaya sızmaması."""
import base64
import json
import logging
import socket
import sys
import zipfile
from pathlib import Path

import pytest

from conftest import ME
from sponsormail import demo, institutions as im, netguard, paths as pathsmod, service
from sponsormail.db import Database
from sponsormail.paths import Paths, user_data_root
from sponsormail.smtp import FakeTransport

SECRET = "Gizli-Uygulama-Sifresi-9x7"


# ---------------------------------------------------------------- ağ
def test_network_guard_blocks_external_and_allows_loopback():
    assert netguard.is_blocking()                           # testler boyunca açık (conftest)
    with pytest.raises(netguard.NetworkBlocked):
        socket.create_connection(("93.184.216.34", 80), timeout=1)
    with pytest.raises(netguard.NetworkBlocked):
        socket.getaddrinfo("smtp.gmail.com", 587)
    with pytest.raises(netguard.NetworkBlocked):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.connect(("8.8.8.8", 53))
        finally:
            s.close()
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    try:
        c = socket.create_connection(("127.0.0.1", srv.getsockname()[1]), timeout=2)
        c.close()
        socket.getaddrinfo("localhost", 80)
    finally:
        srv.close()


def test_smtp_and_ai_cannot_leave_machine_in_guarded_mode():
    from sponsormail.smtp import SmtpConfig, diagnose_smtp
    steps = diagnose_smtp(SmtpConfig(host="mail.etu.edu.tr", port=587), "parola")
    assert steps[0].status == "fail" and "kapalı" in steps[0].detail
    from sponsormail import ai
    with pytest.raises(ai.AIError):
        ai.list_models("http://ollama.example.com:11434", allow_remote=True)


def test_demo_context_uses_fake_transport_only(tmp_path):
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    from sponsormail.ui.common import Ctx
    p = Paths(tmp_path / "demo").ensure()
    ctx = Ctx(p, demo=True)
    try:
        assert isinstance(ctx.transport_factory()(), FakeTransport)
        assert ctx.from_email().endswith(".example")
    finally:
        ctx.db.close()


# ---------------------------------------------------------------- demo / gerçek ayrımı ve yollar
def test_demo_and_real_databases_never_mix(tmp_path):
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    from sponsormail.ui.common import Ctx, ModeMismatch
    real, dem = Paths(tmp_path / "gercek").ensure(), Paths(tmp_path / "gercek" / "demo").ensure()
    assert real.db != dem.db and dem.data.parent == real.data
    Ctx(real, demo=False).db.close()
    Ctx(dem, demo=True).db.close()
    with pytest.raises(ModeMismatch):
        Ctx(real, demo=True)                                # gerçek veri demo olarak açılamaz
    with pytest.raises(ModeMismatch):
        Ctx(dem, demo=False)                                # demo verisi gerçek olarak açılamaz
    assert Database(real.db).get("mode") == "real" and Database(dem.db).get("mode") == "demo"


def test_data_dir_override_and_platform_defaults(monkeypatch, tmp_path):
    monkeypatch.setenv("SPONSORMAIL_DATA_DIR", str(tmp_path / "ozel"))
    assert Paths().data == (tmp_path / "ozel").resolve()            # geriye uyumlu geçersiz kılma
    monkeypatch.delenv("SPONSORMAIL_DATA_DIR")
    home = tmp_path / "ev"
    monkeypatch.setattr(pathsmod.Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    assert user_data_root() == tmp_path / "Roaming" / "AlacakaranlikSponsor"
    monkeypatch.setattr(sys, "platform", "darwin")
    assert user_data_root() == home / "Library" / "Application Support" / "AlacakaranlikSponsor"
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    assert user_data_root() == home / ".local" / "share" / "AlacakaranlikSponsor"
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    assert user_data_root() == tmp_path / "xdg" / "AlacakaranlikSponsor"


def test_tests_never_use_real_user_data_dir():
    real_candidates = [Path.home() / ".local" / "share" / "AlacakaranlikSponsor",
                       Path.home() / "Library" / "Application Support" / "AlacakaranlikSponsor"]
    root = Path(user_data_root()).resolve()
    assert all(root != c.resolve() for c in real_candidates)
    assert "sponsor_test_data_" in str(root)


def test_demo_data_is_not_real():
    import re
    text = demo.DEMO_CSV
    for raw in (demo.reply_docs(ME), demo.reply_deadline(ME), demo.reply_auto(ME), demo.reply_support(ME),
                demo.reply_negative(ME), demo.dsn(ME, "x@y.example", "m@demo.example")):
        text += raw.decode("utf-8", "ignore")
    domains = {a.rsplit("@", 1)[1].lower() for a in re.findall(r"[\w.+-]+@[\w.-]+\w", text)}
    assert domains and all(d.endswith(".example") or d.endswith(".example.c") for d in domains), domains
    urls = re.findall(r"https?://([\w.-]+)", text)
    assert all(u.endswith(".example") for u in urls), urls


# ---------------------------------------------------------------- şifre sızıntısı
def test_redaction_covers_nested_and_unregistered_secrets():
    assert "Abc123xyz" not in service.redact(str({"account": {"password": "Abc123xyz"}}))
    assert "Q1w2e3r4" not in service.redact(json.dumps({"servers": [{"app_password": "Q1w2e3r4"}]}))
    assert "tok-55" not in service.redact("token=tok-55 user=a")
    service.register_secret(SECRET)
    assert SECRET not in service.redact(f"giriş başarısız: {SECRET}")
    try:
        raise RuntimeError(f"login failed for pass {SECRET}")
    except RuntimeError:
        rep = service.error_report(*sys.exc_info())
    assert SECRET not in rep and "RuntimeError" in rep


@pytest.fixture
def own_log(paths):
    """setup_logging süreç başına bir kez bağlanır; bu test kendi log dosyasını denetlesin diye öncekiler sökülür."""
    from logging.handlers import RotatingFileHandler
    root = logging.getLogger()

    def strip():
        for h in [h for h in root.handlers if isinstance(h, RotatingFileHandler)]:
            root.removeHandler(h)
            h.close()
    strip()
    service.setup_logging(paths)
    yield paths.logs / "sponsormail.log"
    strip()


def test_password_never_reaches_db_log_backup_export(db, paths, demo_list, own_log):
    service.register_secret(SECRET)
    lg = logging.getLogger("sponsormail.test")
    lg.error("SMTP hatası: AUTH PLAIN %s", base64.b64encode(SECRET.encode()).decode())
    lg.warning("ayar: %s", {"account": {"email": ME, "password": SECRET}})
    try:
        raise ValueError(f"bağlantı koptu {SECRET}")
    except ValueError:
        lg.exception("beklenmeyen")
    with pytest.raises(ValueError):
        db.set("account", {"email": ME, "smtp_password": SECRET})
    with pytest.raises(ValueError):
        db.set("note", {"text": f"şifre {SECRET}"})
    for h in logging.getLogger().handlers:
        h.flush()
    z = service.create_backup(paths)
    outs = [im.export_status(db, paths.exports / f"durum.{ext}") for ext in ("csv", "xlsx", "json")]
    needles = [SECRET.encode(), base64.b64encode(SECRET.encode())]
    scanned = 0
    for f in list(paths.data.rglob("*")):
        if f.is_file():
            data = f.read_bytes()
            scanned += 1
            assert not any(n in data for n in needles), f"şifre sızdı: {f}"
            if f.suffix in (".zip", ".xlsx"):
                with zipfile.ZipFile(f) as zz:
                    for name in zz.namelist():
                        assert not any(n in zz.read(name) for n in needles), f"şifre sızdı: {f}!{name}"
    assert scanned > 5 and z.exists() and all(o.exists() for o in outs)
    log = own_log.read_text(encoding="utf-8")
    assert "beklenmeyen" in log and "***" in log
