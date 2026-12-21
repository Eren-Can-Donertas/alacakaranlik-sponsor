"""Arayüz ortak parçaları: uygulama bağlamı, arka plan işçisi, tablo yardımcıları."""
from __future__ import annotations

import logging
import traceback

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, Signal, Slot
from PySide6.QtWidgets import (QAbstractItemView, QDialog, QDialogButtonBox, QHeaderView, QLabel, QLineEdit,
                               QMessageBox, QPlainTextEdit, QTableWidget, QTableWidgetItem, QVBoxLayout)

from ..db import Database
from ..paths import Paths
from ..smtp import FakeTransport, SmtpConfig, SmtpTransport

log = logging.getLogger("sponsormail.ui")


class Ctx(QObject):
    """Uygulama bağlamı. Şifre yalnız burada, bellekte tutulur; diske hiç yazılmaz."""
    data_changed = Signal()
    status = Signal(str)

    def __init__(self, paths: Paths, demo: bool):
        super().__init__()
        self.paths, self.demo = paths, demo
        self.db = Database(paths.db)          # yalnız arayüz iş parçacığı kullanır
        self.password: str | None = None
        self.pool = QThreadPool.globalInstance()
        self._jobs: set = set()

    def account(self) -> dict:
        return self.db.get("account", {}) or {}

    def from_email(self) -> str:
        return "uye@demo.example" if self.demo else (self.account().get("email") or "").strip()

    def transport_factory(self):
        if self.demo:
            outdir = self.paths.data / "demo_giden"
            return lambda: FakeTransport(outdir=outdir)
        cfg, pw = SmtpConfig.from_account(self.account()), self.password
        return lambda: SmtpTransport(cfg, pw or "")

    def new_db(self) -> Database:
        """Arka plan iş parçacıkları için ayrı bağlantı."""
        return Database(self.paths.db)

    def run(self, fn, on_done=None, on_error=None, busy: str = ""):
        """fn(db) işlevini havuzda çalıştırır; geri çağrılar HER ZAMAN arayüz iş parçacığında çalışır."""
        w = Worker(self, fn)
        rc = _Receiver(self, on_done, on_error)
        self._jobs.add(rc)
        w.signals.done.connect(rc.done, Qt.QueuedConnection)
        w.signals.error.connect(rc.error, Qt.QueuedConnection)
        w.signals.finished.connect(rc.finished, Qt.QueuedConnection)
        if busy:
            self.status.emit(busy)
        self.pool.start(w)
        return w


class _Receiver(QObject):
    """Arayüz iş parçacığında yaşar; işçi sinyallerini kuyruklu bağlantıyla alır."""

    def __init__(self, ctx, on_done, on_error):
        super().__init__(ctx)
        self.ctx, self.on_done, self.on_error = ctx, on_done, on_error

    @Slot(object)
    def done(self, res):
        if self.on_done:
            self.on_done(res)

    @Slot(str)
    def error(self, msg):
        if self.on_error:
            self.on_error(msg)
        else:
            QMessageBox.warning(None, "Hata", msg)

    @Slot()
    def finished(self):
        self.ctx.status.emit("")
        self.ctx.data_changed.emit()
        self.ctx._jobs.discard(self)
        self.deleteLater()


class _Signals(QObject):
    done = Signal(object)
    error = Signal(str)
    finished = Signal()


class Worker(QRunnable):
    def __init__(self, ctx: Ctx, fn):
        super().__init__()
        self.ctx, self.fn, self.signals = ctx, fn, _Signals()

    def run(self):
        db = None
        try:
            db = self.ctx.new_db()
            res = self.fn(db)
            self.signals.done.emit(res)
        except Exception as e:
            log.error("Arka plan işi başarısız: %s\n%s", e, traceback.format_exc())
            self.signals.error.emit(f"{type(e).__name__}: {e}" if not str(e) else str(e))
        finally:
            if db is not None:
                db.close()
            self.signals.finished.emit()


# --- tablo yardımcıları -----------------------------------------------------------
class SortItem(QTableWidgetItem):
    def __lt__(self, other):
        a, b = self.data(Qt.UserRole + 1), other.data(Qt.UserRole + 1)
        if a is not None and b is not None:
            try:
                return a < b
            except TypeError:
                pass
        return self.text().lower() < other.text().lower()


def make_table(headers: list[str], multi: bool = True) -> QTableWidget:
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.setSelectionMode(QAbstractItemView.ExtendedSelection if multi else QAbstractItemView.SingleSelection)
    t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    t.setAlternatingRowColors(True)
    t.verticalHeader().setVisible(False)
    t.verticalHeader().setDefaultSectionSize(26)
    t.horizontalHeader().setStretchLastSection(True)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
    t.horizontalHeader().setSortIndicator(0, Qt.AscendingOrder)
    t.setSortingEnabled(True)
    t.setWordWrap(False)
    return t


def fill_table(t: QTableWidget, rows: list[tuple[int, list]], widths: list[int] | None = None) -> None:
    """rows: (kimlik, [hücreler]). Hücre (metin, sıralama_anahtarı) çifti de olabilir. Seçim korunur."""
    keep = set(selected_ids(t))
    t.setSortingEnabled(False)
    t.blockSignals(True)
    t.setRowCount(len(rows))
    for r, (rid, cells) in enumerate(rows):
        for c, v in enumerate(cells):
            key = None
            if isinstance(v, tuple):
                v, key = v
            it = SortItem("" if v is None else str(v))
            it.setData(Qt.UserRole, rid)
            if key is not None:
                it.setData(Qt.UserRole + 1, key)
            it.setToolTip(it.text() if len(it.text()) > 30 else "")
            t.setItem(r, c, it)
    t.blockSignals(False)
    t.setSortingEnabled(True)
    if widths and not t.property("sized"):
        for i, w in enumerate(widths):
            t.setColumnWidth(i, w)
        t.setProperty("sized", True)
    if keep:
        t.blockSignals(True)
        for r in range(t.rowCount()):
            if t.item(r, 0).data(Qt.UserRole) in keep:
                t.selectionModel().select(t.model().index(r, 0),
                                          t.selectionModel().SelectionFlag.Select | t.selectionModel().SelectionFlag.Rows)
        t.blockSignals(False)


def selected_ids(t: QTableWidget) -> list[int]:
    rows = sorted({i.row() for i in t.selectedIndexes()})
    return [t.item(r, 0).data(Qt.UserRole) for r in rows if t.item(r, 0) is not None and not t.isRowHidden(r)]


def apply_filter(t: QTableWidget, text: str) -> None:
    from ..institutions import fold
    needle = fold(text.strip())
    for r in range(t.rowCount()):
        hay = " ".join(fold(t.item(r, c).text()) for c in range(t.columnCount()) if t.item(r, c))
        t.setRowHidden(r, bool(needle) and needle not in hay)


def info(parent, text: str, title: str = "Bilgi") -> None:
    QMessageBox.information(parent, title, text)


def warn(parent, text: str, title: str = "Uyarı") -> None:
    QMessageBox.warning(parent, title, text)


def confirm(parent, text: str, title: str = "Onay") -> bool:
    return QMessageBox.question(parent, title, text, QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes


def show_text(parent, title: str, text: str, html: bool = False, ok_text: str | None = None) -> bool:
    """Kaydırılabilir salt okunur metin penceresi. ok_text verilirse Onay/İptal sorar."""
    d = QDialog(parent)
    d.setWindowTitle(title)
    d.resize(820, 620)
    lay = QVBoxLayout(d)
    if html:
        from PySide6.QtWidgets import QTextBrowser
        w = QTextBrowser()
        w.setOpenLinks(False)
        w.setHtml(text)
    else:
        w = QPlainTextEdit(text)
        w.setReadOnly(True)
    lay.addWidget(w)
    bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel if ok_text else QDialogButtonBox.Close)
    if ok_text:
        bb.button(QDialogButtonBox.Ok).setText(ok_text)
        bb.button(QDialogButtonBox.Cancel).setText("Vazgeç")
        bb.accepted.connect(d.accept)
    else:
        bb.button(QDialogButtonBox.Close).setText("Kapat")
    bb.rejected.connect(d.reject)
    lay.addWidget(bb)
    return d.exec() == QDialog.Accepted


def ask_password(parent, email: str) -> str | None:
    d = QDialog(parent)
    d.setWindowTitle("Posta şifresi")
    lay = QVBoxLayout(d)
    from .. import providers
    extra = ("<br><br><b>Gmail kullanıyorsan</b> normal şifren değil, 16 harfli <b>uygulama şifresi</b> gerekir "
             "(Ayarlar > Posta hesabı ekranında nasıl alınacağı yazıyor)." if providers.detect(email) == "gmail" else "")
    lb = QLabel(f"<b>{email}</b> hesabının şifresi.<br>Şifre yalnız bu oturumun belleğinde tutulur; "
                "diske, veritabanına veya loglara yazılmaz ve uygulama kapanınca silinir." + extra)
    lb.setWordWrap(True)
    lay.addWidget(lb)
    e = QLineEdit()
    e.setEchoMode(QLineEdit.Password)
    lay.addWidget(e)
    bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    bb.button(QDialogButtonBox.Ok).setText("Tamam")
    bb.button(QDialogButtonBox.Cancel).setText("Şimdi değil")
    bb.accepted.connect(d.accept)
    bb.rejected.connect(d.reject)
    lay.addWidget(bb)
    if d.exec() == QDialog.Accepted and e.text():
        return e.text()
    return None


def human_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return ""
