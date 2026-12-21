"""Başlatıcı: python -m sponsormail [--demo]"""
from __future__ import annotations

import argparse
import os
import sys

from .paths import Paths, user_data_root
from .team import APP_NAME


def main() -> int:
    ap = argparse.ArgumentParser(prog="sponsormail", description=f"{APP_NAME} masaüstü uygulaması")
    ap.add_argument("--demo", action="store_true", help="Ayrı demo veritabanı ve sahte SMTP ile aç")
    args, _unknown = ap.parse_known_args()

    paths = Paths(user_data_root() / "demo" if args.demo else None).ensure()
    os.environ.setdefault("XDG_CACHE_HOME", str(paths.cache))
    # Bazı GNOME kurulumlarında Qt'nin GNOME tema eklentisi, sistemde bulunmayan bir gsettings anahtarını
    # okurken süreci düşürüyor (GLib-GIO-ERROR ... 'antialiasing'). Sistem ayarına dokunmadan, Qt'nin
    # yerleşik temasını kullanarak bundan kaçınılır. Yerel temayı zorlamak için: SPONSORMAIL_NATIVE_THEME=1
    if sys.platform.startswith("linux") and not os.environ.get("SPONSORMAIL_NATIVE_THEME"):
        os.environ.setdefault("QT_QPA_PLATFORMTHEME", "generic")

    from PySide6.QtWidgets import QApplication, QMessageBox

    from . import compose, demo, service
    from pathlib import Path
    from PySide6.QtGui import QIcon
    app = QApplication(sys.argv[:1])
    app.setApplicationName(APP_NAME)
    app.setStyle("Fusion")
    icon = Path(__file__).resolve().parent / "assets" / "icon.png"
    if icon.exists():
        app.setWindowIcon(QIcon(str(icon)))

    lock = service.AppLock(paths.lock_file)
    if not lock.acquire():
        QMessageBox.warning(None, APP_NAME, f"{APP_NAME} zaten açık.\nAynı anda ikinci bir pencere açılamaz "
                                            "(aynı maili iki kez göndermemek için).")
        return 2
    service.setup_logging(paths)

    from .ui.common import Ctx
    from .ui.main_window import MainWindow
    ctx = Ctx(paths, args.demo)
    compose.seed_templates(ctx.db)
    if args.demo:
        if not ctx.db.get("profile"):
            ctx.db.set("profile", {"full_name": demo.DEMO_NAME, "ekip": "elektrik"})
        samples = paths.data / "demo_ornekler"
        demo.write_static_samples(samples / "yanitlar")
        (samples / "demo_firmalar.csv").write_text(demo.DEMO_CSV, encoding="utf-8")
    win = MainWindow(ctx, lock)
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
