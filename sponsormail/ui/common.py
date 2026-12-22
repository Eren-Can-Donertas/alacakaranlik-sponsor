"""Arayüz ortak parçaları: uygulama bağlamı, arka plan işçisi, tablo yardımcıları."""
from __future__ import annotations

import logging
import traceback

from PySide6.QtCore import QObject, QPoint, QRect, QRunnable, QSize, Qt, QThreadPool, Signal, Slot
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QDialog, QDialogButtonBox, QFrame, QHeaderView,
                               QLabel, QLayout, QLineEdit, QMessageBox, QPlainTextEdit, QScrollArea, QSizePolicy,
                               QStyle, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from ..db import Database
from ..paths import Paths
from ..smtp import FakeTransport, SmtpConfig, SmtpTransport

log = logging.getLogger("sponsormail.ui")


class ModeMismatch(Exception):
    pass


class Ctx(QObject):
    """Uygulama bağlamı. Şifre yalnız burada, bellekte tutulur; diske hiç yazılmaz."""
    data_changed = Signal()
    status = Signal(str)

    def __init__(self, paths: Paths, demo: bool):
        super().__init__()
        self.paths, self.demo = paths, demo
        self.db = Database(paths.db, backup_dir=paths.backups)   # yalnız arayüz iş parçacığı kullanır
        # demo ve gerçek veritabanı birbirine karışmasın: her veritabanı ilk açılışta türüyle işaretlenir
        mode = self.db.get("mode")
        want = "demo" if demo else "real"
        if mode is None:
            self.db.set("mode", want)
        elif mode != want:
            self.db.close()
            raise ModeMismatch(f"Bu veri klasörü {'demo' if mode == 'demo' else 'gerçek'} veriye ait; "
                               f"uygulama {'demo' if demo else 'gerçek'} modda açılmak istendi. Veri klasörü: {paths.data}")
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
        return Database(self.paths.db, backup_dir=self.paths.backups)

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


def ask_unsaved(parent, text: str) -> str:
    """'save' | 'discard' | 'cancel'"""
    box = QMessageBox(QMessageBox.Warning, "Kaydedilmemiş değişiklik", text + "\n\nKaydetmeden devam edersen bu "
                      "değişiklikler kaybolur.", parent=parent)
    b_save = box.addButton("Kaydet", QMessageBox.AcceptRole)
    b_disc = box.addButton("Kaydetmeden devam et", QMessageBox.DestructiveRole)
    b_cancel = box.addButton("Vazgeç", QMessageBox.RejectRole)
    box.setDefaultButton(b_save)
    box.setEscapeButton(b_cancel)
    box.exec()
    c = box.clickedButton()
    return "save" if c is b_save else "discard" if c is b_disc else "cancel"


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


# --- tema ve yerleşim yardımcıları ------------------------------------------------
def is_dark() -> bool:
    app = QApplication.instance()
    return bool(app) and app.palette().color(QPalette.Window).lightness() < 128


def muted() -> str:
    """İkincil (açıklama) metin rengi: açık ve koyu temada okunur kalan, paletten türetilmiş renk."""
    app = QApplication.instance()
    if not app:
        return "#555555"
    return "#b8bec8" if is_dark() else "#4d5562"


def danger() -> str:
    return "#ff8f8f" if is_dark() else "#a11d2b"


def muted_css() -> str:
    return f"color:{muted()};"


class PageContainer(QWidget):
    """Sayfa kabı: kaydırma alanı sayfanın 'tercih edilen' değil 'en küçük' yüksekliğini esas alsın diye
    yükseklik-genişlik (height-for-width) bilgisini dışarı vermez; içerideki yerleşim yine kullanır."""

    def hasHeightForWidth(self):
        return False


def scroll_wrap(w: QWidget, horizontal: bool = False) -> QScrollArea:
    """İçeriği sığmadığında ezmek veya kesmek yerine kaydırılabilir yapar. Yalnız dikey kayan alanın genişliği,
    içeriğin en küçük genişliğinden az olamaz (sağ kenar kesilmesin)."""
    sc = QScrollArea()
    sc.setWidget(w)
    sc.setWidgetResizable(True)
    sc.setFrameShape(QFrame.NoFrame)
    sc.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)     # hiçbir durumda içerik kesilmesin
    if not horizontal:
        sc.setMinimumWidth(w.minimumSizeHint().width() + sc.verticalScrollBar().sizeHint().width() + 4)
    return sc


class FlowLayout(QLayout):
    """Satıra sığmayan düğmeleri alt satıra kaydıran yerleşim (küçük ekranlarda yatay taşmayı önler)."""

    def __init__(self, parent=None, spacing: int = 6):
        super().__init__(parent)
        self._items = []
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(spacing)

    def addItem(self, item):
        self._items.append(item)

    def addStretch(self, *_):          # QHBoxLayout ile uyumluluk; akış yerleşiminde anlamı yok
        pass

    def count(self):
        return len(self._items)

    def itemAt(self, i):
        return self._items[i] if 0 <= i < len(self._items) else None

    def takeAt(self, i):
        return self._items.pop(i) if 0 <= i < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._do_layout(QRect(0, 0, width, 0), True)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._do_layout(rect, False)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        size = QSize()
        for it in self._items:
            size = size.expandedTo(it.minimumSize())
        m = self.contentsMargins()
        return size + QSize(m.left() + m.right(), m.top() + m.bottom())

    def _do_layout(self, rect, test_only):
        m = self.contentsMargins()
        eff = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x, y, line_h = eff.x(), eff.y(), 0
        sp = self.spacing()
        for it in self._items:
            if it.widget() is not None and it.widget().isHidden():
                continue
            hint = it.sizeHint()
            nx = x + hint.width() + sp
            if nx - sp > eff.right() + 1 and line_h > 0:
                x, y = eff.x(), y + line_h + sp
                nx, line_h = x + hint.width() + sp, 0
            if not test_only:
                it.setGeometry(QRect(QPoint(x, y), hint))
            x, line_h = nx, max(line_h, hint.height())
        return y + line_h - rect.y() + m.bottom()


def flow_row(*widgets, spacing: int = 6) -> QWidget:
    """Düğmeleri satıra dizen, sığmazsa alt satıra geçen kap."""
    w = QWidget()
    fl = FlowLayout(w, spacing)
    for x in widgets:
        fl.addWidget(x)
    sp = QSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
    sp.setHeightForWidth(True)
    w.setSizePolicy(sp)
    return w
