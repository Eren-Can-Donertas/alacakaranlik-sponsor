"""Tek örnek kilidi, gizli veri ayıklayan loglama, yedekleme/geri yükleme."""
from __future__ import annotations

import logging
import os
import re
import shutil
import sqlite3
import sys
import zipfile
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
_AUTH_RE = re.compile(r"(AUTH\s+\w+\s+|LOGIN\s+\S+\s+|password[=:]\s*|şifre[=:]\s*)\S+", re.I)


def register_secret(s: str | None) -> None:
    """Oturum şifresi gibi değerleri log filtresine tanıtır (yalnız bellekte tutulur)."""
    if s and len(s) >= 3:
        _secrets.add(s)
        import base64
        _secrets.add(base64.b64encode(s.encode("utf-8")).decode("ascii"))


def redact(text: str) -> str:
    for s in _secrets:
        text = text.replace(s, "***")
    return _AUTH_RE.sub(lambda m: m.group(1) + "***", text)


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
            import traceback
            record.exc_text = redact("".join(traceback.format_exception(*record.exc_info)))[:6000]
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


# --- yedek -----------------------------------------------------------------------
_BACKUP_DIRS = ("ekler", "gonderim_arsivi", "gelen_arsivi", "ice_aktarilan")


def create_backup(paths: Paths, label: str = "") -> Path:
    """DB'nin tutarlı kopyası + ekler + arşivler tek zip'te. Şifre hiçbir yerde saklanmadığı için yedekte de yoktur."""
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out = paths.backups / f"yedek_{stamp}{('_' + label) if label else ''}.zip"
    tmp = paths.backups / f".tmp_{stamp}.sqlite3"
    src = sqlite3.connect(str(paths.db))
    dst = sqlite3.connect(str(tmp))
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    try:
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(tmp, "sponsormail.sqlite3")
            for d in _BACKUP_DIRS:
                base = paths.data / d
                for f in sorted(base.rglob("*")) if base.is_dir() else []:
                    if f.is_file() and not f.is_symlink():
                        z.write(f, str(f.relative_to(paths.data)))
    finally:
        tmp.unlink(missing_ok=True)
    return out


def restore_backup(paths: Paths, zip_path: Path) -> Path:
    """Yedeği geri yükler. Önce mevcut durumun güvenlik yedeğini alır. Çağıran, tüm DB bağlantılarını
    kapatmış olmalı ve işlemden sonra uygulamayı yeniden başlatmalıdır. Güvenlik yedeğinin yolunu döndürür."""
    zip_path = paths.resolve_inside(zip_path, paths.root)
    with zipfile.ZipFile(zip_path) as z:
        names = z.namelist()
        if "sponsormail.sqlite3" not in names:
            raise ValueError("Bu dosya bir Alacakaranlık Sponsor yedeği değil")
        for n in names:
            p = Path(n)
            if p.is_absolute() or ".." in p.parts or (n != "sponsormail.sqlite3" and p.parts[0] not in _BACKUP_DIRS):
                raise ValueError(f"Yedekte beklenmeyen yol: {n}")
        safety = create_backup(paths, "geri_yukleme_oncesi") if paths.db.exists() else None
        for suffix in ("", "-wal", "-shm"):
            Path(str(paths.db) + suffix).unlink(missing_ok=True)
        for d in _BACKUP_DIRS:
            if (paths.data / d).is_dir():
                shutil.rmtree(paths.data / d)
            (paths.data / d).mkdir(parents=True, exist_ok=True)
        for n in names:
            if n.endswith("/"):
                continue
            target = paths.data / n
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(n) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)
    return safety
