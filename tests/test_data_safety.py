"""Veri bütünlüğü: transaction, migration, yedekleme ve geri yükleme. Yalnız geçici klasörler ve yapay kayıtlar."""
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from conftest import ROOT
from sponsormail import compose, institutions as im, service
from sponsormail import db as dbmod
from sponsormail.db import Database, MIGRATIONS, MigrationError, SCHEMA_VERSION, SchemaError
from sponsormail.paths import Paths


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _add_inst(db, name, note="", email=None):
    return db.x("INSERT INTO institutions(name, name_norm, email, email_norm, note, created_at, updated_at) "
                "VALUES(?,?,?,?,?, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
                (name, name.lower(), email or f"{name.lower()}@x.example", email or f"{name.lower()}@x.example",
                 note)).lastrowid


# ---------------------------------------------------------------- transaction
def test_nested_tx_inner_failure_is_not_committed(db):
    with db.tx():
        db.set("dis", 1)
        try:
            with db.tx():
                db.set("ic_yarim", 1)
                raise RuntimeError("iç hata")
        except RuntimeError:
            pass
        db.set("dis2", 2)
    assert db.get("dis") == 1 and db.get("dis2") == 2
    assert db.get("ic_yarim") is None                    # iç bloğun yarım yazdığı kayıt commit edilmedi


def test_nested_tx_success_and_outer_rollback(db):
    try:
        with db.tx():
            with db.tx():
                db.set("ic", 1)
            raise RuntimeError("dış hata")
    except RuntimeError:
        pass
    assert db.get("ic") is None                          # dış transaction geri alınınca iç de geri alınır
    with db.tx():
        with db.tx():
            db.set("ic", 2)
    assert db.get("ic") == 2


# ---------------------------------------------------------------- şema ve migration
def test_newer_schema_is_refused_and_file_untouched(paths):
    d = Database(paths.db)
    d.set("profile", {"full_name": "X Y"})
    d.conn.execute(f"PRAGMA user_version={SCHEMA_VERSION + 3}")
    d.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    d.close()
    before = _sha(paths.db)
    with pytest.raises(SchemaError):
        Database(paths.db)
    assert _sha(paths.db) == before


def _make_old_db(path: Path, version: int):
    conn = sqlite3.connect(path, isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    for i in range(version):
        for stmt in dbmod._split_sql(MIGRATIONS[i]):
            conn.execute(stmt)
    conn.execute(f"PRAGMA user_version={version}")
    conn.execute("INSERT INTO settings(key, value) VALUES('profile', ?)", (json.dumps({"full_name": "Eski Kullanıcı"}),))
    for iid, name in ((5, "Beş A.Ş."), (9, "Dokuz Ltd")):
        conn.execute("INSERT INTO institutions(id, name, name_norm, email, email_norm, note, created_at, updated_at) "
                     "VALUES(?,?,?,?,?,?, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
                     (iid, name, name.lower(), f"f{iid}@x.example", f"f{iid}@x.example", f"not {iid} ığüş"))
        conn.execute("INSERT INTO institution_events(institution_id, at, kind, text) VALUES(?, 'x', 'import', 'e')", (iid,))
    conn.execute("INSERT INTO drafts(institution_id, to_email, subject, body, created_at, updated_at) "
                 "VALUES(9, 'f9@x.example', 'Konu', 'Gövde', 'x', 'x')")
    conn.close()


@pytest.mark.parametrize("old_version", [1, 2])
def test_migration_from_older_version_preserves_everything(paths, old_version):
    _make_old_db(paths.db, old_version)
    d = Database(paths.db, backup_dir=paths.backups)
    try:
        assert d.schema_version() == SCHEMA_VERSION
        assert [r["id"] for r in d.q("SELECT id FROM institutions ORDER BY id")] == [5, 9]
        r = d.one("SELECT * FROM institutions WHERE id=9")
        assert r["note"] == "not 9 ığüş" and r["request_text"] == "" and r["assignee"] == ""
        assert d.get("profile") == {"full_name": "Eski Kullanıcı"}
        assert d.one("SELECT institution_id FROM drafts")["institution_id"] == 9
        assert d.one("SELECT COUNT(*) c FROM institution_events")["c"] == 2
        assert d.integrity_problems() == []
        assert d.migration_backup and d.migration_backup.exists()
    finally:
        d.close()
    b = sqlite3.connect(d.migration_backup)
    assert b.execute("PRAGMA user_version").fetchone()[0] == old_version     # kopya güncelleme ÖNCESİ hâl
    assert b.execute("SELECT COUNT(*) FROM institutions").fetchone()[0] == 2
    b.close()


def test_failed_migration_rolls_back_and_keeps_data(paths, monkeypatch):
    _make_old_db(paths.db, 2)
    bad = MIGRATIONS[:2] + ["ALTER TABLE institutions ADD COLUMN yeni TEXT;\nINSERT INTO yok_tablo VALUES(1);"]
    monkeypatch.setattr(dbmod, "MIGRATIONS", bad)
    with pytest.raises(MigrationError) as e:
        Database(paths.db, backup_dir=paths.backups)
    assert "geri alındı" in str(e.value) and "v2" in str(e.value)
    conn = sqlite3.connect(paths.db)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 2
        cols = [r[1] for r in conn.execute("PRAGMA table_info(institutions)")]
        assert "yeni" not in cols                         # yarım uygulanan adım tamamen geri alındı
        assert conn.execute("SELECT COUNT(*) FROM institutions").fetchone()[0] == 2
    finally:
        conn.close()
    assert list(paths.backups.glob("migration_oncesi_v2_*.sqlite3"))


@pytest.mark.parametrize("deferred", [False, True])
def test_migration_breaking_foreign_keys_is_rolled_back(db, deferred):
    v = db.schema_version()
    ins = ("INSERT INTO drafts(institution_id, to_email, subject, body, created_at, updated_at) "
           "VALUES(99999, 'a@x.example', 's', 'b', 'x', 'x');")
    # ertelenmiş denetimde ihlal ancak commit'te görülür: commit'ten ÖNCEKİ foreign_key_check bunu yakalamalı
    bad = MIGRATIONS + [("PRAGMA defer_foreign_keys=ON;\n" if deferred else "") + ins]
    with pytest.raises(MigrationError) as e:
        db.migrate(bad)
    assert ("foreign_key_check" if deferred else "FOREIGN KEY") in str(e.value)
    assert db.schema_version() == v and db.one("SELECT COUNT(*) c FROM drafts WHERE institution_id=99999")["c"] == 0


def test_settings_refuse_nested_secrets(db):
    for key, value in (("smtp_password", "x"), ("account", {"email": "a@x.example", "smtp_password": "x"}),
                       ("account", {"servers": [{"host": "h", "app_password": "x"}]}), ("ai", {"api_key": "k"}),
                       ("x", {"Şifre": "y"}), ("y", {"token": "z"})):
        with pytest.raises(ValueError):
            db.set(key, value)
    service.register_secret("Oturum-Sifresi-77")
    with pytest.raises(ValueError):
        db.set("account", {"email": "a@x.example", "note": "Oturum-Sifresi-77"})
    db.set("account", {"email": "a@x.example", "username": "a", "smtp_host": "h", "sent_copy": False})
    assert db.get("account")["username"] == "a"


# ---------------------------------------------------------------- yedek
def _zip_db_value(z_path: Path, sql: str):
    with zipfile.ZipFile(z_path) as z, __import__("tempfile").TemporaryDirectory() as td:
        f = Path(td) / "x.sqlite3"
        f.write_bytes(z.read(service.DB_NAME))
        c = sqlite3.connect(f)
        try:
            return c.execute(sql).fetchone()
        finally:
            c.close()


def test_backup_contains_latest_wal_writes(db, paths):
    iid = _add_inst(db, "WalFirma", note="WAL'daki son not")
    wal = Path(str(paths.db) + "-wal")
    assert wal.exists() and wal.stat().st_size > 0      # kayıt henüz ana dosyaya aktarılmadı (WAL'da)
    z = service.create_backup(paths)
    assert _zip_db_value(z, f"SELECT note FROM institutions WHERE id={iid}") == ("WAL'daki son not",)
    info = service.verify_backup(z)
    assert info.has_manifest and info.counts["firma"] >= 1 and info.schema_version == SCHEMA_VERSION


def test_backups_in_same_second_do_not_overwrite(db, paths):
    zs = [service.create_backup(paths, "ayni") for _ in range(4)]
    assert len({z.name for z in zs}) == 4 and all(z.exists() for z in zs)
    for z in zs:
        service.verify_backup(z)


def test_half_written_backup_is_never_published(db, paths, monkeypatch):
    good = service.create_backup(paths)
    before = sorted(p.name for p in paths.backups.iterdir())

    def broken(*a, **k):
        raise OSError("disk doldu (simüle)")
    monkeypatch.setattr(service, "verify_backup", broken)
    with pytest.raises(service.BackupError):
        service.create_backup(paths)
    after = sorted(p.name for p in paths.backups.iterdir())
    assert after == before                                # yarım dosya, .part veya rezervasyon kalmadı
    monkeypatch.undo()
    service.verify_backup(good)                            # önceki yedek sağlam


def test_truncated_and_non_zip_backups_rejected(db, paths):
    z = service.create_backup(paths)
    half = paths.backups / "yedek_yarim.zip"
    half.write_bytes(z.read_bytes()[: z.stat().st_size // 2])
    notzip = paths.backups / "yedek_sahte.zip"
    notzip.write_bytes(b"bu bir zip degil")
    for bad in (half, notzip):
        with pytest.raises(service.BackupError):
            service.verify_backup(bad)


def test_tampered_member_rejected(db, paths, tmp_path):
    (paths.attachments / "dosya.pdf").write_bytes(b"%PDF orijinal")
    z = service.create_backup(paths)
    t = tmp_path / "degistirilmis.zip"
    with zipfile.ZipFile(z) as src, zipfile.ZipFile(t, "w") as dst:
        for i in src.infolist():
            data = src.read(i.filename)
            if i.filename == "ekler/dosya.pdf":
                data = b"%PDF degistirildi"
            dst.writestr(i, data)
    with pytest.raises(service.BackupError, match="SHA-256"):
        service.verify_backup(t)


def _zip_with(path: Path, members: dict, db_bytes: bytes | None = None, symlink: str | None = None):
    with zipfile.ZipFile(path, "w") as z:
        if db_bytes is not None:
            z.writestr(service.DB_NAME, db_bytes)
        for name, data in members.items():
            info = zipfile.ZipInfo("x")
            info.filename = name                 # ZipInfo Windows'ta '\\'yi '/' yapar; adı ham hâliyle yaz
            z.writestr(info, data)
        if symlink:
            info = zipfile.ZipInfo(symlink)
            info.external_attr = (0o120777 << 16)
            z.writestr(info, "/etc/passwd")
    return path


@pytest.mark.parametrize("members,symlink,match", [
    ({"../disari.txt": b"x"}, None, "güvenli olmayan"),
    ({"/mutlak.txt": b"x"}, None, "güvenli olmayan"),
    ({"ekler/../../disari.txt": b"x"}, None, "güvenli olmayan"),
    ({"C:/windows.txt": b"x"}, None, "güvenli olmayan"),
    ({"ekler\\..\\..\\disari.txt": b"x"}, None, "güvenli olmayan"),     # her platformda reddedilmeli
    pytest.param({"ekler\\ters.txt": b"x"}, None, "güvenli olmayan", marks=pytest.mark.skipif(
        sys.platform == "win32", reason="Windows'ta zipfile okurken '\\'yi '/' yapar; ad o hâliyle güvenli (ekler/ters.txt)")),
    ({"beklenmeyen.txt": b"x"}, None, "beklenmeyen"),
    ({}, "ekler/link", "symlink"),
])
def test_malicious_archives_rejected(db, paths, tmp_path, members, symlink, match):
    copy = tmp_path / "tutarli.sqlite3"
    dbmod.sqlite_backup(paths.db, copy)            # WAL içeriği dahil tutarlı kopya
    dbb = copy.read_bytes()
    z = _zip_with(tmp_path / "kotu.zip", members, dbb, symlink)
    with pytest.raises(service.BackupError, match=match):
        service.verify_backup(z)


def test_duplicate_members_and_size_limits_rejected(db, paths, tmp_path, monkeypatch):
    dbb = paths.db.read_bytes()
    dup = tmp_path / "cift.zip"
    with zipfile.ZipFile(dup, "w") as z:
        z.writestr(service.DB_NAME, dbb)
        z.writestr("ekler/a.pdf", b"1")
        with pytest.warns(UserWarning):
            z.writestr("ekler/a.pdf", b"2")
    with pytest.raises(service.BackupError, match="birden çok"):
        service.verify_backup(dup)
    big = _zip_with(tmp_path / "buyuk.zip", {"ekler/b.bin": b"\0" * 5000}, dbb)
    monkeypatch.setattr(service, "MAX_TOTAL_BYTES", 1000)
    with pytest.raises(service.BackupError, match="çok büyük"):
        service.verify_backup(big)
    nodb = _zip_with(tmp_path / "dbsiz.zip", {"ekler/c.pdf": b"x"})
    monkeypatch.undo()
    with pytest.raises(service.BackupError, match="veritabanı yok"):
        service.verify_backup(nodb)


# ---------------------------------------------------------------- geri yükleme
def test_restore_roundtrip_note_and_attachments(db, paths):
    iid = _add_inst(db, "NotFirma", note="Test 001 — ığüşöç İĞÜŞÖÇ")
    (paths.attachments / "proje.pdf").write_bytes(b"%PDF proje")
    z = service.create_backup(paths)
    db.x("UPDATE institutions SET note='sonradan değişti' WHERE id=?", (iid,))
    (paths.attachments / "proje.pdf").unlink()
    (paths.attachments / "yeni.pdf").write_bytes(b"yeni")
    db.close()
    res = service.restore_backup(paths, z, expect_mode=None)
    d2 = Database(paths.db)
    try:
        assert d2.one("SELECT note FROM institutions WHERE id=?", (iid,))["note"] == "Test 001 — ığüşöç İĞÜŞÖÇ"
        assert d2.integrity_problems() == []
    finally:
        d2.close()
    assert (paths.attachments / "proje.pdf").read_bytes() == b"%PDF proje"
    assert not (paths.attachments / "yeni.pdf").exists()
    # güvenlik yedeği, geri yüklemeden önceki (değişmiş) hâli içerir
    assert _zip_db_value(res.safety_backup, f"SELECT note FROM institutions WHERE id={iid}") == ("sonradan değişti",)
    assert not list(paths.data.glob(".geri_yukleme_*")) and not list(paths.data.glob(".eski_*"))
    assert not (paths.data / "geri_yukleme_durumu.json").exists()


def test_restore_error_midway_rolls_back(db, paths, monkeypatch):
    iid = _add_inst(db, "Korunan", note="ÖNCEKİ")
    (paths.attachments / "onceki.pdf").write_bytes(b"onceki")
    z = service.create_backup(paths)
    db.x("UPDATE institutions SET note='GÜNCEL' WHERE id=?", (iid,))
    (paths.attachments / "guncel.pdf").write_bytes(b"guncel")
    db.close()
    real, calls = os.replace, {"n": 0}

    def flaky(a, b):
        calls["n"] += 1
        if calls["n"] == 4:                              # birkaç öğe taşındıktan sonra hata
            raise OSError("disk hatası (simüle)")
        return real(a, b)
    monkeypatch.setattr(service, "_move", flaky)
    with pytest.raises(service.RestoreError, match="geri yerine kondu"):
        service.restore_backup(paths, z)
    d2 = Database(paths.db)
    try:
        assert d2.one("SELECT note FROM institutions WHERE id=?", (iid,))["note"] == "GÜNCEL"   # mevcut veri aynen
    finally:
        d2.close()
    assert (paths.attachments / "guncel.pdf").exists()
    assert not list(paths.data.glob(".eski_*")) and not (paths.data / "geri_yukleme_durumu.json").exists()


def test_restore_rejected_before_any_change(db, paths, tmp_path):
    iid = _add_inst(db, "Dokunulmaz", note="aynen kalmalı")
    db.close()
    before = {p.name: _sha(p) for p in paths.data.iterdir() if p.is_file()}
    bad = tmp_path / "yedek_bozuk.zip"
    bad.write_bytes(b"PK\x03\x04 bozuk")
    with pytest.raises(service.BackupError):
        service.restore_backup(paths, bad)
    after = {p.name: _sha(p) for p in paths.data.iterdir() if p.is_file()}
    assert before == after and not list(paths.backups.glob("yedek_*geri_yukleme_oncesi*"))


def test_restore_refuses_demo_backup_into_real_data(paths, tmp_path):
    d = Database(paths.db)
    d.set("mode", "demo")
    d.close()
    z = service.create_backup(paths)
    with pytest.raises(service.RestoreError, match="demo"):
        service.restore_backup(paths, z, expect_mode="real")


def test_restore_v100_backup_without_manifest(db, paths, tmp_path):
    iid = _add_inst(db, "EskiBicim", note="v1.0.0 yedeği")
    (paths.attachments / "cv.pdf").write_bytes(b"cv")
    db.close()
    old = tmp_path / "yedek_eski.zip"
    tmpdb = tmp_path / "kopya.sqlite3"
    dbmod.sqlite_backup(paths.db, tmpdb)
    with zipfile.ZipFile(old, "w", zipfile.ZIP_DEFLATED) as z:      # v1.0.0'ın yazdığı biçim
        z.write(tmpdb, service.DB_NAME)
        z.write(paths.attachments / "cv.pdf", "ekler/cv.pdf")
    info = service.verify_backup(old)
    assert not info.has_manifest
    (paths.attachments / "cv.pdf").unlink()
    service.restore_backup(paths, old)
    assert (paths.attachments / "cv.pdf").read_bytes() == b"cv"


def test_interrupted_restore_is_recovered_on_next_start(db, paths, tmp_path):
    iid = _add_inst(db, "Kesinti", note="ÖNCEKİ VERİ")
    (paths.attachments / "onceki.pdf").write_bytes(b"onceki")
    z = service.create_backup(paths)
    db.x("UPDATE institutions SET note='GÜNCEL VERİ' WHERE id=?", (iid,))
    db.close()
    # geri yükleme ayrı bir süreçte çalışır ve yer değiştirmenin ortasında süreç ÖLDÜRÜLÜR (os._exit)
    code = (
        "import os, sys; sys.path.insert(0, %r)\n"
        "from pathlib import Path\n"
        "from sponsormail import service\n"
        "from sponsormail.paths import Paths\n"
        "n = {'c': 0}\n"
        "real = os.replace\n"
        "def killer(a, b):\n"
        "    n['c'] += 1\n"
        "    if n['c'] == 3: os._exit(9)\n"
        "    real(a, b)\n"
        "service._move = killer\n"
        "service.restore_backup(Paths(%r), Path(%r))\n") % (str(ROOT), str(paths.data), str(z))
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, timeout=120)
    assert r.returncode == 9, r.stderr.decode(errors="replace")
    journal = paths.data / "geri_yukleme_durumu.json"
    assert journal.exists() and json.loads(journal.read_text(encoding="utf-8"))["state"] == "swapping"
    msg = service.recover_interrupted_restore(paths)
    assert msg and "geri yerine" in msg
    d2 = Database(paths.db)
    try:
        assert d2.one("SELECT note FROM institutions WHERE id=?", (iid,))["note"] == "GÜNCEL VERİ"
        assert d2.integrity_problems() == []
    finally:
        d2.close()
    assert not journal.exists() and not list(paths.data.glob(".eski_*")) and not list(paths.data.glob(".geri_yukleme_*"))
    assert service.recover_interrupted_restore(paths) is None      # ikinci açılışta yapılacak bir şey yok
