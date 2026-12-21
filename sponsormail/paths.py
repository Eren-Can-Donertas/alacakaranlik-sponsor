"""Veri dizinleri. Veriler programın yanında değil, kullanıcının kendi uygulama-verisi klasöründe tutulur;
böylece uygulama güncellense (yeniden kurulsa) bile veriler silinmez.

  Windows : %APPDATA%\\AlacakaranlikSponsor
  macOS   : ~/Library/Application Support/AlacakaranlikSponsor
  Linux   : ~/.local/share/AlacakaranlikSponsor   ($XDG_DATA_HOME varsa onun altı)

SPONSORMAIL_DATA_DIR ortam değişkeni ile başka bir yer seçilebilir.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from .team import APP_ID

ROOT = Path(__file__).resolve().parent.parent       # kaynak kod kökü (paketlenmiş sürümde salt okunurdur)


def user_data_root() -> Path:
    env = os.environ.get("SPONSORMAIL_DATA_DIR")
    if env:
        return Path(env)
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
    return base / APP_ID


class PathError(ValueError):
    pass


def _inside(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


class Paths:
    """Bir veri dizinine (gerçek: <kullanıcı-verisi>/, demo: <kullanıcı-verisi>/demo) bağlı yollar."""

    def __init__(self, data_dir: Path | str | None = None):
        if data_dir is None:
            data_dir = user_data_root()
        self.data = Path(data_dir).resolve()
        self.root = self.data          # yedek geri yükleme yalnız veri dizini içinden yapılır
        self.db = self.data / "sponsormail.sqlite3"
        self.attachments = self.data / "ekler"
        self.imports = self.data / "ice_aktarilan"
        self.logs = self.data / "loglar"
        self.backups = self.data / "yedekler"
        self.sent_archive = self.data / "gonderim_arsivi"
        self.inbox_archive = self.data / "gelen_arsivi"
        self.exports = self.data / "disa_aktarim"
        self.cache = self.data / "onbellek"
        self.lock_file = self.data / "uygulama.lock"

    def ensure(self) -> "Paths":
        for d in (self.data, self.attachments, self.imports, self.logs, self.backups,
                  self.sent_archive, self.inbox_archive, self.exports, self.cache):
            d.mkdir(parents=True, exist_ok=True)
        return self

    # --- güvenli yol çözümü -------------------------------------------------
    def resolve_inside(self, rel_or_abs: str | Path, base: Path | None = None) -> Path:
        """Yolu çözer; symlink/.. ile `base` (varsayılan: veri dizini) dışına
        çıkıyorsa PathError fırlatır."""
        base = (base or self.data).resolve()
        p = Path(rel_or_abs)
        if not p.is_absolute():
            p = base / p
        real = Path(os.path.realpath(p))
        if not _inside(real, base):
            raise PathError(f"Yol izin verilen dizinin dışında: {rel_or_abs}")
        return real

    def rel(self, p: Path) -> str:
        return str(Path(p).resolve().relative_to(self.data))
