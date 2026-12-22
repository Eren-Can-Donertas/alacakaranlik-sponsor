import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# Otomatik testler HİÇBİR ZAMAN gerçek kullanıcı veri klasörünü kullanmaz: varsayılan veri yolu oturum boyunca
# geçici bir klasöre yönlendirilir (Paths() açıkça yol verilmeden çağrılsa bile).
_SESSION_DATA = Path(tempfile.mkdtemp(prefix="sponsor_test_data_"))
os.environ["SPONSORMAIL_DATA_DIR"] = str(_SESSION_DATA)

from sponsormail import compose, demo, institutions as inst_mod  # noqa: E402
from sponsormail.db import Database  # noqa: E402
from sponsormail.paths import Paths  # noqa: E402

ME = "uye@etu.example"
TEAM = "alacakaranlik.iha@gmail.com"


@pytest.fixture(autouse=True, scope="session")
def _no_network_no_real_dirs():
    """Testler boyunca süreç içi ağ kilidi: yalnız loopback. Gerçek posta sunucusuna asla bağlanılmaz."""
    from sponsormail import netguard
    from sponsormail.paths import user_data_root
    assert Path(user_data_root()) == _SESSION_DATA
    netguard.block_external()
    yield
    netguard.unblock()


UI_DIALOGS = (("show_text", True), ("info", None), ("warn", None), ("confirm", True))


@pytest.fixture
def ui_dialogs(monkeypatch):
    """Modal pencereleri (testi kilitlerdi) kaydeden sahteleriyle değiştirir. ask_unsaved yanıtı ayarlanabilir."""
    from sponsormail.ui import (common, drafts_page, institutions_page, main_window, queue_page, replies_page,
                                settings_page)
    shown = []
    state = {"unsaved": "cancel"}
    for mod in (common, drafts_page, institutions_page, main_window, queue_page, replies_page, settings_page):
        for name, ret in UI_DIALOGS:
            if hasattr(mod, name):
                monkeypatch.setattr(mod, name, lambda *a, _n=name, _r=ret, **k: (shown.append((_n, a[1:])), _r)[1])
        if hasattr(mod, "ask_unsaved"):
            monkeypatch.setattr(mod, "ask_unsaved", lambda *a, **k: (shown.append(("ask_unsaved", a[1:])),
                                                                    state["unsaved"])[1])
    return shown, state


@pytest.fixture
def paths(tmp_path):
    return Paths(tmp_path / "data").ensure()


@pytest.fixture
def db(paths):
    d = Database(paths.db)
    compose.seed_templates(d)
    d.set("account", {"email": ME, "username": ME})
    d.set("profile", {"full_name": demo.DEMO_NAME, "ekip": "elektrik"})
    d.set("limits", {"interval_sec": 0, "per_hour": 1000, "per_day": 1000, "max_attempts": 3})
    yield d
    d.close()


@pytest.fixture
def demo_list(db, paths, tmp_path):
    f = tmp_path / "liste.csv"
    f.write_text(demo.DEMO_CSV, encoding="utf-8")
    headers, _ = inst_mod.read_table(f)
    rep = inst_mod.import_institutions(db, paths, f, inst_mod.guess_mapping(headers), campaign="Demo")
    return rep


def inst_by_email(db, email):
    return db.one("SELECT * FROM institutions WHERE email_norm=?", (email,))


def approved_draft(db, paths, email, **kw):
    i = inst_by_email(db, email)
    did = compose.create_draft(db, i["id"], **kw)
    err = compose.approve_draft(db, paths, did)
    assert err == "", err
    return did
