"""Başlatıcı: python -m sponsormail [--demo]"""
from __future__ import annotations

import argparse
import logging
import os
import sqlite3
import sys
from pathlib import Path

from .paths import Paths, user_data_root
from .team import APP_NAME

log = logging.getLogger("sponsormail.main")


def install_excepthook(app_paths: Paths) -> None:
    """Yakalanmamış hatalar sessizce kaybolmasın (pencereli Windows/Mac paketinde konsol yoktur): loga yazılır ve
    kullanıcıya şifreleri ayıklanmış kısa bir bildirim gösterilir."""
    from . import service
    showing = {"on": False}

    def hook(exc_type, exc, tb):
        if issubclass(exc_type, KeyboardInterrupt):
            return sys.__excepthook__(exc_type, exc, tb)
        log.error("Yakalanmamış hata", exc_info=(exc_type, exc, tb))
        if showing["on"]:
            return
        try:
            from PySide6.QtWidgets import QApplication, QMessageBox
            if QApplication.instance() is None:
                return
            showing["on"] = True
            box = QMessageBox(QMessageBox.Critical, APP_NAME,
                              "Beklenmeyen bir hata oldu; son işlem tamamlanmamış olabilir.\n\n"
                              f"{service.redact(f'{exc_type.__name__}: {exc}')[:400]}\n\n"
                              f"Ayrıntı: {app_paths.logs / 'sponsormail.log'}")
            box.setDetailedText(service.error_report(exc_type, exc, tb))
            box.exec()
        except Exception:
            pass
        finally:
            showing["on"] = False
    sys.excepthook = hook


def self_test() -> int:
    """Paket doğrulaması (CI ve kurulum sonrası): geçici bir klasörde, ağ kapalıyken veritabanını kurar, bütünlüğü
    denetler, ana pencereyi oluşturur, doğrulanmış bir yedek alır. Gerçek kullanıcı verisine dokunmaz. 0 = başarılı."""
    import tempfile
    from . import netguard
    netguard.block_external()
    with tempfile.TemporaryDirectory(prefix="sponsor_selftest_") as td:
        os.environ["SPONSORMAIL_DATA_DIR"] = td
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication(sys.argv[:1])
        from . import compose, service
        from .ui.common import Ctx
        from .ui.main_window import MainWindow
        paths = Paths(Path(td) / "demo").ensure()
        lock = service.AppLock(paths.lock_file)
        if not lock.acquire():
            return 5
        try:
            ctx = Ctx(paths, True)
            compose.seed_templates(ctx.db)
            if ctx.db.integrity_problems():
                return 6
            win = MainWindow(ctx, lock)
            win.show()
            app.processEvents()
            service.verify_backup(service.create_backup(paths))
            win._restored = True              # kapanışta soru sorulmasın
            win.close()
            ctx.pool.waitForDone(10000)
            ctx.db.close()
        except Exception:
            import traceback
            traceback.print_exc()
            return 7
        finally:
            lock.release()
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(prog="sponsormail", description=f"{APP_NAME} masaüstü uygulaması")
    ap.add_argument("--demo", action="store_true", help="Ayrı demo veritabanı ve sahte SMTP ile aç")
    ap.add_argument("--self-test", action="store_true", help=argparse.SUPPRESS)
    args, _unknown = ap.parse_known_args()
    if args.self_test:
        return self_test()

    if args.demo:
        # demo: sahte veriyle çalışırken hiçbir koşulda dış ağa bağlanılmaz (yalnız loopback)
        from . import netguard
        netguard.block_external()
    paths = Paths(user_data_root() / "demo" if args.demo else None).ensure()
    os.environ.setdefault("XDG_CACHE_HOME", str(paths.cache))
    # Bazı GNOME kurulumlarında Qt'nin GNOME tema eklentisi, sistemde bulunmayan bir gsettings anahtarını
    # okurken süreci düşürüyor (GLib-GIO-ERROR ... 'antialiasing'). Sistem ayarına dokunmadan, Qt'nin
    # yerleşik temasını kullanarak bundan kaçınılır. Yerel temayı zorlamak için: SPONSORMAIL_NATIVE_THEME=1
    if sys.platform.startswith("linux") and not os.environ.get("SPONSORMAIL_NATIVE_THEME"):
        os.environ.setdefault("QT_QPA_PLATFORMTHEME", "generic")

    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication, QMessageBox

    from . import compose, db as dbmod, demo, service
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
    install_excepthook(paths)
    notice = service.recover_interrupted_restore(paths)

    from .ui.common import Ctx, ModeMismatch
    from .ui.main_window import MainWindow
    try:
        ctx = Ctx(paths, args.demo)
    except (dbmod.SchemaError, dbmod.MigrationError, ModeMismatch, sqlite3.DatabaseError) as e:
        log.error("Veritabanı açılamadı: %s", e)
        QMessageBox.critical(None, APP_NAME, f"Veriler açılamadı; hiçbir şey değiştirilmedi.\n\n{e}\n\n"
                                             f"Veri klasörü: {paths.data}")
        lock.release()
        return 3
    if ctx.db.migration_backup:
        log.info("Veritabanı güncellendi; güncelleme öncesi kopya: %s", ctx.db.migration_backup)
    compose.seed_templates(ctx.db)
    if args.demo:
        if not ctx.db.get("profile"):
            ctx.db.set("profile", {"full_name": demo.DEMO_NAME, "ekip": "elektrik"})
        samples = paths.data / "demo_ornekler"
        demo.write_static_samples(samples / "yanitlar")
        (samples / "demo_firmalar.csv").write_text(demo.DEMO_CSV, encoding="utf-8")
    win = MainWindow(ctx, lock)
    win.show()
    if notice:
        QMessageBox.information(win, APP_NAME, notice)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
