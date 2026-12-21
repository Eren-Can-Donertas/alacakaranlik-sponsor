"""IMAP: salt okunur senkronizasyon (BODY.PEEK, UIDVALIDITY+UID), tanılama, Sent klasörü kopyası.

Sunucuda hiçbir ileti okunmuş işaretlenmez, taşınmaz veya silinmez. Yalnız başvurularla ilgili
görünen iletilerin gövdesi indirilir; diğerlerinin yalnız başlıklarına bakılır ve kaydedilmez.
"""
from __future__ import annotations

import imaplib
import re
import socket
import ssl
import time
from dataclasses import dataclass, field
from datetime import timedelta

from .db import Database
from .mailparse import parse_message
from .paths import Paths
from .smtp import Step, _cert_summary, tls_context
from .timeutil import now_iso, now_utc
from . import tracking

_HDR_FIELDS = ("MESSAGE-ID IN-REPLY-TO REFERENCES FROM TO CC SUBJECT DATE AUTO-SUBMITTED PRECEDENCE "
               "CONTENT-TYPE X-AUTOREPLY X-AUTORESPOND")
_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


@dataclass
class ImapConfig:
    host: str = ""
    port: int = 993
    tls_mode: str = "ssl"          # ssl (993) | starttls (143)
    username: str = ""
    email: str = ""
    timeout: int = 30

    @classmethod
    def from_account(cls, acc: dict) -> "ImapConfig":
        return cls(host=acc.get("imap_host", ""), port=int(acc.get("imap_port", 993) or 993),
                   tls_mode=acc.get("imap_tls", "ssl"), username=acc.get("username") or acc.get("email", ""),
                   email=acc.get("email", ""))


def connect(cfg: ImapConfig, password: str | None = None):
    """Doğrulanmış TLS ile bağlanır; şifre verilirse oturum açar. TLS olmadan LOGIN yapılmaz."""
    if cfg.tls_mode == "starttls":
        conn = imaplib.IMAP4(cfg.host, cfg.port, timeout=cfg.timeout)
        conn.starttls(ssl_context=tls_context())
    else:
        conn = imaplib.IMAP4_SSL(cfg.host, cfg.port, ssl_context=tls_context(), timeout=cfg.timeout)
    if not isinstance(conn.sock, ssl.SSLSocket):
        conn.shutdown()
        raise ssl.SSLError("TLS kurulamadı")
    if password is not None:
        conn.login(cfg.username, password)
    return conn


def diagnose_imap(cfg: ImapConfig, password: str | None = None) -> list[Step]:
    """IMAP'i SMTP'den bağımsız sınar: ağ, TLS sertifikası, CAPABILITY, (şifre varsa) oturum ve INBOX."""
    steps: list[Step] = []
    names = ["Ağ bağlantısı", "TLS / sertifika", "CAPABILITY yanıtı", "Kimlik doğrulama", "INBOX (salt okunur)"]

    def skip_from(i):
        for n in names[i:]:
            steps.append(Step(n, "skip", "Önceki adım başarısız olduğu için denenmedi"))
    if not cfg.host:
        steps.append(Step(names[0], "fail", "IMAP sunucusu girilmedi"))
        skip_from(1)
        return steps
    try:
        s = socket.create_connection((cfg.host, cfg.port), timeout=cfg.timeout)
        ip = s.getpeername()[0]
        s.close()
        steps.append(Step(names[0], "ok", f"{cfg.host} → {ip}, port {cfg.port} açık"))
    except OSError as e:
        steps.append(Step(names[0], "fail", f"{cfg.host}:{cfg.port} bağlantısı kurulamadı: {e}. "
                                            "Bu port kapalı olabilir; güncel IMAP bilgisini BTM'den doğrulayın."))
        skip_from(1)
        return steps
    conn = None
    try:
        try:
            conn = connect(cfg)
            steps.append(Step(names[1], "ok", _cert_summary(conn.sock)))
        except ssl.SSLCertVerificationError as e:
            steps.append(Step(names[1], "fail", f"Sertifika doğrulanamadı: {e.verify_message}. Doğrulama kapatılamaz."))
            skip_from(2)
            return steps
        except (ssl.SSLError, OSError, imaplib.IMAP4.error) as e:
            steps.append(Step(names[1], "fail", f"TLS/IMAP el sıkışması başarısız: {e}"))
            skip_from(2)
            return steps
        caps = [c.upper() if isinstance(c, str) else c.decode().upper() for c in (conn.capabilities or ())]
        if "IMAP4REV1" in caps or "IMAP4REV2" in caps:
            steps.append(Step(names[2], "ok", "Sunucu IMAP konuşuyor: " + " ".join(caps[:14])))
        else:
            steps.append(Step(names[2], "fail", "Yanıtta IMAP4rev1 yok: " + " ".join(caps[:14])))
            skip_from(3)
            return steps
        if not password:
            steps.append(Step(names[3], "skip", "Şifre girilmedi; oturum denenmedi (IMAP henüz HAZIR sayılmaz)"))
            skip_from(4)
            return steps
        if "LOGINDISABLED" in caps:
            steps.append(Step(names[3], "fail", "Sunucu LOGIN'i devre dışı bırakmış (LOGINDISABLED)"))
            skip_from(4)
            return steps
        try:
            conn.login(cfg.username, password)
            steps.append(Step(names[3], "ok", f"Oturum açıldı ({cfg.username})"))
        except imaplib.IMAP4.error as e:
            steps.append(Step(names[3], "fail", f"Sunucu reddetti: {_err(e)} (kullanıcı adı/şifre veya kurumsal politika)"))
            skip_from(4)
            return steps
        typ, dat = conn.select("INBOX", readonly=True)
        if typ == "OK":
            sent = find_sent_folder(conn)
            steps.append(Step(names[4], "ok", f"INBOX açıldı ({int(dat[0])} ileti). Gönderilmiş klasörü: "
                                              f"{sent or 'bulunamadı'}"))
        else:
            steps.append(Step(names[4], "fail", f"INBOX açılamadı: {dat}"))
        return steps
    finally:
        if conn is not None:
            try:
                conn.logout()
            except Exception:
                pass


def _err(e) -> str:
    s = e.args[0] if e.args else e
    if isinstance(s, bytes):
        s = s.decode("utf-8", errors="replace")
    return str(s)[:300]


@dataclass
class SyncReport:
    checked: int = 0
    stored: int = 0
    uidvalidity_changed: bool = False
    notes: list[str] = field(default_factory=list)

    def summary(self) -> str:
        s = f"{self.checked} yeni başlık incelendi, {self.stored} ilgili ileti kaydedildi"
        if self.uidvalidity_changed:
            s += "; UIDVALIDITY değişmişti, klasör baştan tarandı (mükerrer kayıt oluşmadı)"
        return s


def _uidvalidity(conn) -> int:
    typ, dat = conn.response("UIDVALIDITY")
    if dat and dat[0]:
        return int(dat[0])
    raise imaplib.IMAP4.error("Sunucu UIDVALIDITY bildirmedi")


def _fetch_pairs(dat) -> list[tuple[int, bytes]]:
    out = []
    for item in dat or []:
        if isinstance(item, tuple) and len(item) >= 2:
            m = re.search(rb"UID (\d+)", item[0])
            if m:
                out.append((int(m.group(1)), item[1]))
    return out


def sync_folder(db: Database, paths: Paths, conn, account: str, folder: str = "INBOX",
                first_days: int = 120, full_rescan: bool = False, progress=None) -> SyncReport:
    """Açılışta/aralıklarla çağrılır; son görülen UID'den sonrasını tamamlar."""
    rep = SyncReport()
    typ, dat = conn.select(folder, readonly=True)       # EXAMINE: bayraklar değişmez
    if typ != "OK":
        raise imaplib.IMAP4.error(f"{folder} açılamadı: {dat}")
    uv = _uidvalidity(conn)
    st = db.one("SELECT * FROM imap_state WHERE account=? AND folder=?", (account, folder))
    last_uid = st["last_uid"] if st else 0
    if st and st["uidvalidity"] != uv:
        rep.uidvalidity_changed = True
        last_uid = 0
    if full_rescan:
        last_uid = 0
    if last_uid == 0:
        since = now_utc() - timedelta(days=first_days)
        crit = f"SINCE {since.day:02d}-{_MONTHS[since.month - 1]}-{since.year}"
        typ, dat = conn.uid("SEARCH", None, crit)
    else:
        typ, dat = conn.uid("SEARCH", None, f"UID {last_uid + 1}:*")
    if typ != "OK":
        raise imaplib.IMAP4.error(f"SEARCH başarısız: {dat}")
    uids = sorted(int(u) for u in (dat[0] or b"").split() if int(u) > last_uid)
    own = tracking.own_addresses(db)
    max_uid = last_uid
    for i in range(0, len(uids), 50):
        chunk = uids[i:i + 50]
        typ, dat = conn.uid("FETCH", ",".join(map(str, chunk)), f"(UID BODY.PEEK[HEADER.FIELDS ({_HDR_FIELDS})])")
        if typ != "OK":
            raise imaplib.IMAP4.error(f"FETCH başarısız: {dat}")
        for uid, hdr in _fetch_pairs(dat):
            rep.checked += 1
            max_uid = max(max_uid, uid)
            try:
                pm = parse_message(hdr)
            except Exception:
                continue
            if pm.from_addr in own:
                continue
            if db.one("SELECT 1 FROM messages WHERE folder=? AND uidvalidity=? AND uid=? AND account=?",
                      (folder, uv, uid, account)):
                continue
            if pm.kind != "dsn" and tracking.find_match(db, pm).strength == "none":
                continue        # başvurularla ilgisiz: gövde indirilmez, kaydedilmez
            typ2, dat2 = conn.uid("FETCH", str(uid), "(UID BODY.PEEK[])")
            pairs = _fetch_pairs(dat2) if typ2 == "OK" else []
            if not pairs:
                rep.notes.append(f"UID {uid} gövdesi alınamadı")
                continue
            _id, created = tracking.store_message(db, paths, pairs[0][1], source="imap", account=account,
                                                  folder=folder, uidvalidity=uv, uid=uid, direction="in",
                                                  only_if_matched=True)
            if created:
                rep.stored += 1
        if progress:
            progress(min(i + 50, len(uids)), len(uids))
    with db.tx():
        db.x("INSERT INTO imap_state(account, folder, uidvalidity, last_uid, synced_at) VALUES(?,?,?,?,?) "
             "ON CONFLICT(account, folder) DO UPDATE SET uidvalidity=excluded.uidvalidity, "
             "last_uid=excluded.last_uid, synced_at=excluded.synced_at", (account, folder, uv, max_uid, now_iso()))
    return rep


# --- Gönderilmiş klasörü -----------------------------------------------------------
_LIST_RE = re.compile(rb'\((?P<flags>[^)]*)\)\s+(?:"(?P<delim>[^"]*)"|NIL)\s+(?P<name>.+)$')


def find_sent_folder(conn) -> str | None:
    try:
        typ, dat = conn.list()
    except imaplib.IMAP4.error:
        return None
    if typ != "OK":
        return None
    names, special = [], None
    for line in dat or []:
        if not isinstance(line, bytes):
            continue
        m = _LIST_RE.match(line)
        if not m:
            continue
        name = m.group("name").strip().decode("ascii", errors="replace")
        if b"\\Noselect" in m.group("flags"):
            continue
        if b"\\Sent" in m.group("flags"):
            special = name
        names.append(name)
    if special:
        return special
    cands = ["sent", "sent items", "sent messages", "inbox.sent", "gönderilmiş öğeler", "g&apY-nderilmi&avg- &anY-&avg-eler",
             "gonderilmis ogeler", "gönderilenler", "[gmail]/sent mail"]
    for n in names:
        if n.strip('"').lower() in cands:
            return n
    return None


def sent_contains(conn, folder: str, message_id: str) -> bool:
    typ, _ = conn.select(folder, readonly=True)
    if typ != "OK":
        return False
    typ, dat = conn.uid("SEARCH", None, "HEADER", "Message-ID", f'"<{message_id}>"')
    return typ == "OK" and bool((dat[0] or b"").split())


def append_sent(conn, folder: str, raw: bytes, message_id: str) -> str:
    """Kopya Sent klasöründe yoksa ekler. Sonuç metni döndürür; hata gönderimi etkilemez."""
    if sent_contains(conn, folder, message_id):
        return "Sent klasöründe zaten var"
    typ, dat = conn.append(folder, "(\\Seen)", imaplib.Time2Internaldate(time.time()), raw)
    if typ != "OK":
        raise imaplib.IMAP4.error(f"APPEND başarısız: {dat}")
    return "Sent klasörüne kopyalandı"
