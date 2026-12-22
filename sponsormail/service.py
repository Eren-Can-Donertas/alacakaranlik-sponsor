"""Tek örnek kilidi, gizli veri ayıklayan loglama, doğrulanmış yedekleme ve güvenli geri yükleme."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import traceback
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .paths import Paths

# --- tek örnek kilidi -------------------------------------------------------------
class AppLock:
    """İşletim sistemi düzeyinde dosya kilidi; süreç ölünce kendiliğinden bırakılır."""

    def __init__(self, path: Path):
        self.path, self._fh = Path(path), None

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(self.path, "a+")
        try:
            if sys.platform == "win32":
                import msvcrt
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fh.close()
            return False
        fh.seek(0)
        fh.truncate()
        fh.write(str(os.getpid()))
        fh.flush()
        self._fh = fh
        return True

    def release(self) -> None:
        if self._fh is not None:
            try:
                if sys.platform == "win32":
                    import msvcrt
                    self._fh.seek(0)
                    msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            self._fh.close()
            self._fh = None


# --- loglama ---------------------------------------------------------------------
_secrets: set[str] = set()
_AUTH_RE = re.compile(r"(AUTH\s+\w+\s+|LOGIN\s+\S+\s+|"
                      r"[\"']?(?:password|passwd|parola|şifre|sifre|app_password|secret|token)[\"']?\s*[=:]\s*[\"']?)"
                      r"([^\s\"',;}]+)", re.I)


def register_secret(s: str | None) -> None:
    """Oturum şifresi gibi değerleri log filtresine tanıtır (yalnız bellekte tutulur)."""
    if s and len(s) >= 3:
        _secrets.add(s)
        import base64
        _secrets.add(base64.b64encode(s.encode("utf-8")).decode("ascii"))


def contains_secret(text: str) -> bool:
    return any(s in text for s in _secrets)


def redact(text: str) -> str:
    for s in sorted(_secrets, key=len, reverse=True):
        text = text.replace(s, "***")
    return _AUTH_RE.sub(lambda m: m.group(1) + "***", text)


def error_report(exc_type, exc, tb, limit: int = 8000) -> str:
    """Kullanıcıya gösterilecek / loga yazılacak hata metni; şifreler ayıklanmış."""
    return redact("".join(traceback.format_exception(exc_type, exc, tb)))[:limit]


class RedactFilter(logging.Filter):
    MAX = 2000

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:
            msg = str(record.msg)
        msg = redact(msg)
        if len(msg) > self.MAX:        # tam posta gövdeleri loga düşmesin
            msg = msg[:self.MAX] + " …[kısaltıldı]"
        record.msg, record.args = msg, None
        if record.exc_info:
            record.exc_text = error_report(*record.exc_info, limit=6000)
            record.exc_info = None
        return True


def setup_logging(paths: Paths) -> None:
    root = logging.getLogger()
    if any(isinstance(h, RotatingFileHandler) for h in root.handlers):
        return
    h = RotatingFileHandler(paths.logs / "sponsormail.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    h.addFilter(RedactFilter())
    root.addHandler(h)
    root.setLevel(logging.INFO)


log = logging.getLogger("sponsormail.service")

# --- yedek -----------------------------------------------------------------------
DB_NAME = "sponsormail.sqlite3"
MANIFEST = "manifest.json"
BACKUP_FORMAT = "alacakaranlik-sponsor-yedek"
_BACKUP_DIRS = ("ekler", "gonderim_arsivi", "gelen_arsivi", "ice_aktarilan")
MAX_MEMBERS = 100_000
MAX_MEMBER_BYTES = 2 * 1024 ** 3
MAX_TOTAL_BYTES = 4 * 1024 ** 3
MAX_RATIO = 1000                      # sıkıştırma oranı üst sınırı (zip bombası)
_JOURNAL = "geri_yukleme_durumu.json"
_move = os.replace                    # testlerde hata enjeksiyonu için ayrı ad


class BackupError(Exception):
    """Yedek oluşturulamadı veya doğrulanamadı."""


class RestoreError(Exception):
    """Geri yükleme yapılmadı ya da yarıda geri alındı; mevcut veriler korunur."""


@dataclass
class BackupInfo:
    path: Path
    created_at: str = ""
    app_version: str = ""
    schema_version: int = 0
    mode: str = ""
    counts: dict = field(default_factory=dict)
    files: int = 0
    total_bytes: int = 0
    has_manifest: bool = False


@dataclass
class RestoreResult:
    info: BackupInfo
    safety_backup: Path | None


def _sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _counts(conn: sqlite3.Connection) -> dict:
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    out = {}
    for label, sql, table in (("firma", "SELECT COUNT(*) FROM institutions", "institutions"),
                              ("taslak", "SELECT COUNT(*) FROM drafts", "drafts"),
                              ("gönderim", "SELECT COUNT(*) FROM outbox", "outbox"),
                              ("ileti", "SELECT COUNT(*) FROM messages", "messages"),
                              ("şablon", "SELECT COUNT(*) FROM templates", "templates"),
                              ("geçmiş kaydı", "SELECT COUNT(*) FROM institution_events", "institution_events")):
        if table in tables:
            out[label] = conn.execute(sql).fetchone()[0]
    return out


def _db_facts(db_file: Path) -> tuple[list[str], int, dict, str, set]:
    """(bütünlük sorunları, şema sürümü, sayımlar, mod, tablolar) — dosyanın geçici bir kopyası üzerinde."""
    from .db import integrity_problems
    conn = sqlite3.connect(str(db_file))
    try:
        try:
            problems = integrity_problems(conn)
        except sqlite3.DatabaseError as e:
            return [f"SQLite dosyası okunamadı: {e}"], 0, {}, "", set()
        schema = conn.execute("PRAGMA user_version").fetchone()[0]
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        mode = ""
        if "settings" in tables:
            row = conn.execute("SELECT value FROM settings WHERE key='mode'").fetchone()
            if row:
                try:
                    mode = json.loads(row[0])
                except ValueError:
                    mode = ""
        return problems, schema, _counts(conn), mode, tables
    finally:
        conn.close()


def _reserve_name(directory: Path, label: str) -> tuple[Path, Path]:
    """Aynı saniyede alınan yedekler birbirini ezmesin: benzersiz ad + özel (exclusive) rezervasyon."""
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    base = f"yedek_{stamp}{('_' + re.sub(r'[^A-Za-z0-9_-]', '_', label)) if label else ''}"
    for n in range(1, 10_000):
        final = directory / (f"{base}.zip" if n == 1 else f"{base}_{n}.zip")
        marker = directory / f".{final.name}.rezerve"
        if final.exists():
            continue
        try:
            fd = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            continue
        os.close(fd)
        if final.exists():                    # rezervasyon sırasında başkası yazdıysa
            marker.unlink(missing_ok=True)
            continue
        return final, marker
    raise BackupError("Benzersiz yedek adı bulunamadı")


def create_backup(paths: Paths, label: str = "") -> Path:
    """Veritabanının SQLite yedekleme API'siyle alınmış tutarlı kopyası (WAL'daki son kayıtlar dahil) + ekler +
    arşivler + manifest (her dosyanın SHA-256'sı) tek zip'te. Zip önce gizli bir '.part' dosyasına yazılır,
    tam doğrulanır, sonra nihai adına taşınır; yarım kalan yedek hiçbir zaman 'yedek_*.zip' olarak görünmez.
    Şifre hiçbir yerde saklanmadığı için yedekte de yoktur."""
    from . import __version__
    from .db import sqlite_backup
    if not paths.db.exists():
        raise BackupError("Yedeklenecek veritabanı yok")
    paths.backups.mkdir(parents=True, exist_ok=True)
    final, marker = _reserve_name(paths.backups, label)
    part = final.with_name("." + final.name + ".part")
    work = Path(tempfile.mkdtemp(prefix=".yedek_", dir=paths.backups))
    try:
        dbcopy = work / DB_NAME
        sqlite_backup(paths.db, dbcopy)
        problems, schema, counts, mode, _tables = _db_facts(dbcopy)
        if problems:
            raise BackupError("Veritabanı bütünlük denetiminden geçemedi; yedek alınmadı: " + "; ".join(problems[:3]))
        files: dict[str, dict] = {}
        total = 0
        with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as z:
            sources = [(dbcopy, DB_NAME)]
            for d in _BACKUP_DIRS:
                base = paths.data / d
                for f in sorted(base.rglob("*")) if base.is_dir() else []:
                    if f.is_file() and not f.is_symlink():
                        sources.append((f, f.relative_to(paths.data).as_posix()))
            for src, arc in sources:
                info = zipfile.ZipInfo.from_file(src, arc)
                info.compress_type = zipfile.ZIP_DEFLATED
                h, size = hashlib.sha256(), 0
                with open(src, "rb") as fin, z.open(info, "w", force_zip64=True) as fout:
                    for chunk in iter(lambda: fin.read(1 << 20), b""):
                        h.update(chunk)
                        size += len(chunk)
                        fout.write(chunk)
                files[arc] = {"size": size, "sha256": h.hexdigest()}
                total += size
            manifest = {"format": BACKUP_FORMAT, "format_version": 2, "app_version": __version__,
                        "schema_version": schema, "mode": mode, "created_at": datetime.now().astimezone().isoformat(),
                        "counts": counts, "files": files, "total_bytes": total}
            z.writestr(MANIFEST, json.dumps(manifest, ensure_ascii=False, indent=1))
        with open(part, "rb+") as f:
            os.fsync(f.fileno())
        verify_backup(part)
        _move(part, final)
        return final
    except BackupError:
        raise
    except Exception as e:
        raise BackupError(f"Yedek alınamadı: {type(e).__name__}: {e}") from e
    finally:
        shutil.rmtree(work, ignore_errors=True)
        part.unlink(missing_ok=True)
        marker.unlink(missing_ok=True)


def _check_members(infos: list[zipfile.ZipInfo]) -> None:
    if len(infos) > MAX_MEMBERS:
        raise BackupError(f"Arşivde çok fazla dosya var ({len(infos)})")
    seen: set[str] = set()
    total = 0
    has_db = False
    for i in infos:
        n = i.filename
        if (not n or n.startswith(("/", "\\")) or "\\" in n or ":" in n or "\x00" in n
                or any(ord(c) < 32 for c in n)):
            raise BackupError(f"Yedekte güvenli olmayan dosya adı: {n!r}")
        parts = n.rstrip("/").split("/")
        if any(p in ("", ".", "..") for p in parts):
            raise BackupError(f"Yedekte güvenli olmayan yol: {n!r}")
        key = "/".join(parts).casefold()
        if key in seen:
            raise BackupError(f"Yedekte aynı dosya birden çok kez var: {n!r}")
        seen.add(key)
        if ((i.external_attr >> 16) & 0o170000) == 0o120000:
            raise BackupError(f"Yedekte sembolik bağlantı (symlink) var: {n!r}")
        if i.flag_bits & 0x1:
            raise BackupError(f"Yedekte şifreli dosya var: {n!r}")
        if n in (DB_NAME, MANIFEST):
            if i.is_dir():
                raise BackupError(f"Beklenmeyen klasör: {n!r}")
            has_db = has_db or n == DB_NAME
        elif parts[0] not in _BACKUP_DIRS:
            raise BackupError(f"Yedekte beklenmeyen dosya: {n!r}")
        elif len(parts) == 1 and not i.is_dir():
            raise BackupError(f"Yedekte beklenmeyen dosya: {n!r}")
        if i.is_dir():
            continue
        if i.file_size > MAX_MEMBER_BYTES:
            raise BackupError(f"Yedekteki dosya çok büyük: {n!r}")
        if i.file_size > 10 * 1024 ** 2 and i.file_size > MAX_RATIO * max(i.compress_size, 1):
            raise BackupError(f"Şüpheli sıkıştırma oranı (zip bombası olabilir): {n!r}")
        total += i.file_size
    if total > MAX_TOTAL_BYTES:
        raise BackupError("Yedeğin açılmış boyutu çok büyük")
    if not has_db:
        raise BackupError("Bu dosya bir Alacakaranlık Sponsor yedeği değil (veritabanı yok)")


def _extract(z: zipfile.ZipFile, info: zipfile.ZipInfo, root: Path) -> Path:
    """Tek üyeyi kök dizinin İÇİNE, bildirilen boyutu aşmadan çıkarır."""
    parts = info.filename.rstrip("/").split("/")
    target = root.joinpath(*parts)
    real_root = Path(os.path.realpath(root))
    if not Path(os.path.realpath(target)).is_relative_to(real_root):
        raise BackupError(f"Yedekteki yol hedef klasörün dışına çıkıyor: {info.filename!r}")
    if info.is_dir():
        target.mkdir(parents=True, exist_ok=True)
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    written = 0
    with z.open(info) as src, open(target, "xb") as dst:
        for chunk in iter(lambda: src.read(1 << 20), b""):
            written += len(chunk)
            if written > info.file_size:
                raise BackupError(f"Yedekteki dosya bildirilen boyutundan büyük: {info.filename!r}")
            dst.write(chunk)
    return target


def _read_manifest(z: zipfile.ZipFile) -> dict | None:
    if MANIFEST not in z.namelist():
        return None
    try:
        m = json.loads(z.read(MANIFEST).decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as e:
        raise BackupError(f"Yedek bilgisi (manifest) okunamadı: {e}")
    if not isinstance(m, dict) or m.get("format") != BACKUP_FORMAT or not isinstance(m.get("files"), dict):
        raise BackupError("Yedek bilgisi (manifest) tanınmayan biçimde")
    return m


def verify_backup(zip_path: Path | str) -> BackupInfo:
    """Yedeği hiçbir şeye dokunmadan baştan sona doğrular: ZIP yapısı ve CRC, dosya adları/symlink/tekrar/
    boyut sınırları, manifest'teki SHA-256 değerleri, veritabanının integrity_check / foreign_key_check sonucu
    ve şema sürümü. Sorun varsa BackupError."""
    from .db import REQUIRED_TABLES, SCHEMA_VERSION
    p = Path(zip_path)
    if not p.is_file():
        raise BackupError("Yedek dosyası bulunamadı")
    if not zipfile.is_zipfile(p):
        raise BackupError("Dosya geçerli bir ZIP değil (bozuk veya yarım kalmış olabilir)")
    try:
        z = zipfile.ZipFile(p)
    except (zipfile.BadZipFile, OSError) as e:
        raise BackupError(f"ZIP açılamadı: {e}")
    with z:
        infos = z.infolist()
        _check_members(infos)
        manifest = _read_manifest(z)
        listed = set((manifest or {}).get("files", {}))
        with tempfile.TemporaryDirectory(prefix="yedek_dogrula_") as td:
            total = 0
            for i in infos:
                if i.is_dir() or i.filename == MANIFEST:
                    continue
                if manifest is not None and i.filename not in listed:
                    raise BackupError(f"Yedekte manifest'te olmayan dosya var: {i.filename!r}")
                h = hashlib.sha256()
                size = 0
                try:
                    if i.filename == DB_NAME:
                        f = _extract(z, i, Path(td))
                        size, digest = f.stat().st_size, _sha256_file(f)
                    else:
                        with z.open(i) as src:          # CRC, okumanın sonunda denetlenir
                            for chunk in iter(lambda: src.read(1 << 20), b""):
                                h.update(chunk)
                                size += len(chunk)
                        digest = h.hexdigest()
                except (zipfile.BadZipFile, OSError, EOFError) as e:
                    raise BackupError(f"Arşiv bozuk ({i.filename}): {e}")
                if manifest is not None:
                    exp = manifest["files"].get(i.filename) or {}
                    if exp.get("sha256") != digest or exp.get("size") != size:
                        raise BackupError(f"Yedekteki dosya bozulmuş (SHA-256 uyuşmuyor): {i.filename}")
                total += size
            if manifest is not None:
                missing = listed - {i.filename for i in infos}
                if missing:
                    raise BackupError("Yedekte eksik dosya var: " + ", ".join(sorted(missing)[:5]))
            problems, schema, counts, mode, tables = _db_facts(Path(td) / DB_NAME)
        if problems:
            raise BackupError("Yedekteki veritabanı bozuk: " + "; ".join(problems[:3]))
        if schema > SCHEMA_VERSION:
            raise BackupError(f"Yedek daha yeni bir uygulama sürümüne ait (şema v{schema}); önce uygulamayı güncelleyin")
        missing_tables = [t for t in REQUIRED_TABLES if t not in tables]
        if missing_tables:
            raise BackupError("Yedekteki veritabanında beklenen tablolar yok: " + ", ".join(missing_tables))
        m = manifest or {}
        return BackupInfo(path=p, created_at=m.get("created_at", ""), app_version=m.get("app_version", ""),
                          schema_version=schema, mode=mode, counts=counts,
                          files=sum(1 for i in infos if not i.is_dir() and i.filename != MANIFEST),
                          total_bytes=total, has_manifest=manifest is not None)


def current_counts(paths: Paths) -> dict:
    if not paths.db.exists():
        return {}
    conn = sqlite3.connect(str(paths.db), timeout=30)
    try:
        return _counts(conn)
    finally:
        conn.close()


def _journal_path(paths: Paths) -> Path:
    return paths.data / _JOURNAL


def _write_journal(paths: Paths, data: dict) -> None:
    j = _journal_path(paths)
    tmp = j.with_name(j.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, j)


def _remove(p: Path) -> None:
    if p.is_dir() and not p.is_symlink():
        shutil.rmtree(p)
    elif p.exists() or p.is_symlink():
        p.unlink()


def restore_backup(paths: Paths, zip_path: Path | str, expect_mode: str | None = None) -> RestoreResult:
    """Yedeği güvenle geri yükler. Çağıran tüm veritabanı bağlantılarını kapatmış olmalı ve sonra uygulamayı
    yeniden başlatmalıdır.

    Sıra: (1) yedek tamamen doğrulanır; (2) veri klasörü içindeki geçici bir 'staging' klasörüne çıkarılır ve
    çıkarılan dosyalar yeniden doğrulanır; (3) mevcut durumun güvenlik yedeği alınır; (4) bir durum günlüğü
    yazılıp mevcut veriler kenara taşınır, yerlerine yenileri konur. Herhangi bir adım başarısız olursa
    mevcut verilere dokunulmamış olur ya da kenara taşınanlar geri konur (RestoreError). Süreç (4) sırasında
    kesilirse bir sonraki açılışta recover_interrupted_restore() önceki verileri geri koyar."""
    info = verify_backup(zip_path)
    if expect_mode and info.mode and info.mode != expect_mode:
        raise RestoreError(f"Bu yedek {'demo' if info.mode == 'demo' else 'gerçek'} veriye ait; "
                           f"{'demo' if expect_mode == 'demo' else 'gerçek'} veriye geri yüklenemez")
    paths.data.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".geri_yukleme_", dir=paths.data))
    try:
        with zipfile.ZipFile(zip_path) as z:
            infos = z.infolist()
            _check_members(infos)
            manifest = _read_manifest(z)
            for i in infos:
                if i.filename != MANIFEST:
                    _extract(z, i, staging)
        for d in _BACKUP_DIRS:
            (staging / d).mkdir(exist_ok=True)
        # çıkarılan dosyalar yeniden doğrulanır (doğrulama ile çıkarma arasında zip değişmiş olabilir)
        if manifest is not None:
            for name, exp in manifest["files"].items():
                f = staging.joinpath(*name.split("/"))
                if not f.is_file() or _sha256_file(f) != exp.get("sha256"):
                    raise RestoreError(f"Çıkarılan dosya doğrulanamadı: {name}")
        problems, schema, *_ = _db_facts(staging / DB_NAME)
        from .db import SCHEMA_VERSION
        if problems or schema > SCHEMA_VERSION:
            raise RestoreError("Çıkarılan veritabanı doğrulanamadı: " + "; ".join(problems[:3] or [f"şema v{schema}"]))
        safety = create_backup(paths, "geri_yukleme_oncesi") if paths.db.exists() else None
        _swap_in(paths, staging)
        log.info("Yedek geri yüklendi: %s (güvenlik yedeği: %s)", Path(zip_path).name, safety)
        return RestoreResult(info, safety)
    except (BackupError, RestoreError):
        raise
    except Exception as e:
        raise RestoreError(f"Geri yükleme yapılamadı: {type(e).__name__}: {e}. Mevcut veriler değiştirilmedi.") from e
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _swap_in(paths: Paths, staging: Path) -> None:
    old = Path(tempfile.mkdtemp(prefix=".eski_", dir=paths.data))
    items = [DB_NAME, DB_NAME + "-wal", DB_NAME + "-shm", *_BACKUP_DIRS]
    journal = {"state": "swapping", "old": old.name, "staging": staging.name, "items": items,
               "at": datetime.now().astimezone().isoformat()}
    _write_journal(paths, journal)
    saved: list[str] = []      # kenara taşınan mevcut öğeler
    placed: list[str] = []     # yerine konan yeni öğeler
    try:
        for name in items:
            cur = paths.data / name
            if cur.exists() or cur.is_symlink():
                _move(cur, old / name)
                saved.append(name)
            new = staging / name
            if new.exists():
                _move(new, cur)
                placed.append(name)
    except BaseException as e:
        errors = []
        for name in reversed(placed):
            try:
                os.replace(paths.data / name, staging / name)
            except OSError as e2:
                errors.append(f"{name}: {e2}")
        for name in reversed(saved):
            try:
                if (paths.data / name).exists():
                    _remove(paths.data / name)
                os.replace(old / name, paths.data / name)
            except OSError as e2:
                errors.append(f"{name}: {e2}")
        if errors:
            # günlük ve kenara alınan veriler BIRAKILIR: bir sonraki açılışta recover_interrupted_restore tamamlar
            raise RestoreError(f"Geri yükleme yarıda kaldı ve geri alma tamamlanamadı ({'; '.join(errors)}). "
                               f"Önceki veriler '{old.name}' klasöründe duruyor; uygulama yeniden açıldığında geri "
                               "konacak.") from e
        shutil.rmtree(old, ignore_errors=True)
        _journal_path(paths).unlink(missing_ok=True)
        raise RestoreError(f"Geri yükleme sırasında hata oldu ({type(e).__name__}: {e}); önceki veriler geri "
                           "yerine kondu.") from e
    _write_journal(paths, {**journal, "state": "done"})
    shutil.rmtree(old, ignore_errors=True)
    _journal_path(paths).unlink(missing_ok=True)


def recover_interrupted_restore(paths: Paths) -> str | None:
    """Açılışta, veritabanı açılmadan ÖNCE çağrılır (tek örnek kilidi alındıktan sonra). Yarıda kesilmiş bir
    geri yüklemenin kenara aldığı önceki verileri geri koyar ve artık geçici klasörleri temizler."""
    j = _journal_path(paths)
    msg = None
    if j.exists():
        try:
            data = json.loads(j.read_text(encoding="utf-8"))
            old, staging = paths.data / data["old"], paths.data / data["staging"]
            items = list(data["items"])
        except (ValueError, KeyError, TypeError, OSError) as e:
            log.error("Geri yükleme günlüğü okunamadı, dokunulmadı: %s", e)
            return f"Yarım kalmış bir geri yükleme günlüğü okunamadı ({j}); veriler değiştirilmedi."
        if data.get("state") == "swapping":
            for name in items:
                src, cur = old / name, paths.data / name
                if src.exists() or src.is_symlink():
                    if cur.exists() or cur.is_symlink():
                        _remove(cur)
                    os.replace(src, cur)
            msg = "Önceki oturumda yarıda kalan bir geri yükleme bulundu; önceki veriler geri yerine kondu."
            log.warning(msg)
        shutil.rmtree(old, ignore_errors=True)
        shutil.rmtree(staging, ignore_errors=True)
        j.unlink(missing_ok=True)
    for stale in paths.data.glob(".geri_yukleme_*"):
        shutil.rmtree(stale, ignore_errors=True)       # yalnız açılmış yedek kopyası; asıl veri değil
    if paths.backups.is_dir():
        for stale in list(paths.backups.glob(".yedek_*")) + list(paths.backups.glob(".*.part")) + \
                list(paths.backups.glob(".*.rezerve")):
            _remove(stale) if stale.exists() else None
    return msg
