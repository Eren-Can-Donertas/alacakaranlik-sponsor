"""POP3 (yalnız TLS, salt okunur): UIDL ile tekrar önleme, TOP ile alma. Sunucudan ASLA silinmez.

Kullanılan komutlar: CAPA, USER/PASS, STAT, UIDL, TOP, RSET, QUIT. DELE ve RETR hiç gönderilmez.
RETR yerine TOP kullanılır: bazı sunucular (Dovecot dahil) RETR edilen iletiyi "okundu" işaretleyebilir;
TOP bunu yapmaz. Çıkmadan önce RSET gönderilir.
"""
from __future__ import annotations

import poplib
import socket
import ssl
from dataclasses import dataclass
from datetime import timedelta

from .db import Database
from .imap import SyncReport
from .mailparse import parse_message
from .paths import Paths
from .smtp import Step, _cert_summary, tls_context
from .timeutil import now_iso, now_utc, parse_iso
from . import tracking

FULL_LINES = 10_000_000      # TOP n <çok büyük> = iletinin tamamı, okunmuş işaretlemeden


@dataclass
class Pop3Config:
    host: str = ""
    port: int = 995
    username: str = ""
    email: str = ""
    timeout: int = 30

    @classmethod
    def from_account(cls, acc: dict) -> "Pop3Config":
        return cls(host=acc.get("imap_host", ""), port=int(acc.get("imap_port", 995) or 995),
                   username=acc.get("username") or acc.get("email", ""), email=acc.get("email", ""))


def connect(cfg: Pop3Config, password: str | None = None):
    conn = poplib.POP3_SSL(cfg.host, cfg.port, timeout=cfg.timeout, context=tls_context())
    if password is not None:
        conn.user(cfg.username)
        conn.pass_(password)
    return conn


def close(conn) -> None:
    """Oturumu hiçbir değişiklik bırakmadan kapatır."""
    try:
        conn.rset()
    except Exception:
        pass
    try:
        conn.quit()
    except Exception:
        try:
            conn.close()
        except Exception:
            pass


def _err(e) -> str:
    s = e.args[0] if e.args else e
    if isinstance(s, bytes):
        s = s.decode("utf-8", errors="replace")
    return str(s)[:300]


def diagnose_pop3(cfg: Pop3Config, password: str | None = None) -> list[Step]:
    names = ["Ağ bağlantısı", "TLS / sertifika", "CAPA yanıtı", "Kimlik doğrulama", "Posta kutusu (salt okunur)"]
    steps: list[Step] = []

    def skip_from(i):
        for n in names[i:]:
            steps.append(Step(n, "skip", "Önceki adım başarısız olduğu için denenmedi"))
    if not cfg.host:
        steps.append(Step(names[0], "fail", "POP3 sunucusu girilmedi"))
        skip_from(1)
        return steps
    try:
        s = socket.create_connection((cfg.host, cfg.port), timeout=cfg.timeout)
        ip = s.getpeername()[0]
        s.close()
        steps.append(Step(names[0], "ok", f"{cfg.host} → {ip}, port {cfg.port} açık"))
    except OSError as e:
        steps.append(Step(names[0], "fail", f"{cfg.host}:{cfg.port} bağlantısı kurulamadı: {e}"))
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
        except (ssl.SSLError, OSError, poplib.error_proto) as e:
            steps.append(Step(names[1], "fail", f"TLS/POP3 el sıkışması başarısız: {e}"))
            skip_from(2)
            return steps
        try:
            caps = conn.capa()
        except poplib.error_proto:
            caps = {}
        missing = [c for c in ("UIDL", "TOP") if c not in caps]
        if missing:
            steps.append(Step(names[2], "fail", f"Sunucu gerekli komutları bildirmiyor: {', '.join(missing)} "
                                                f"(karşılama: {_err(poplib.error_proto(conn.getwelcome()))})"))
            skip_from(3)
            return steps
        steps.append(Step(names[2], "ok", f"{conn.getwelcome().decode('ascii', 'replace')} — " + " ".join(sorted(caps))))
        if not password:
            steps.append(Step(names[3], "skip", "Şifre girilmedi; oturum denenmedi (POP3 henüz HAZIR sayılmaz)"))
            skip_from(4)
            return steps
        try:
            conn.user(cfg.username)
            conn.pass_(password)
            steps.append(Step(names[3], "ok", f"Oturum açıldı ({cfg.username})"))
        except poplib.error_proto as e:
            steps.append(Step(names[3], "fail", f"Sunucu reddetti: {_err(e)} (kullanıcı adı/şifre veya kurumsal politika)"))
            skip_from(4)
            return steps
        n, size = conn.stat()
        steps.append(Step(names[4], "ok", f"{n} ileti görünüyor. Hiçbir ileti silinmez veya okunmuş işaretlenmez. "
                                          "Not: POP3 yalnız gelen kutusunu gösterir; 'Gönderilmiş' klasörüne erişemez."))
        return steps
    finally:
        if conn is not None:
            close(conn)


def _top(conn, num: int, lines: int) -> bytes:
    _resp, data, _octets = conn.top(num, lines)
    return b"\r\n".join(data) + b"\r\n"


def sync_pop3(db: Database, paths: Paths, conn, account: str, first_days: int = 120,
              full_rescan: bool = False, progress=None) -> SyncReport:
    """Yeni (UIDL'i daha önce görülmemiş) iletileri en yeniden eskiye inceler. Yalnız başvurularla
    ilgili iletilerin tamamı alınır; diğerlerinin yalnız başlıklarına bakılır ve kaydedilmez."""
    rep = SyncReport()
    if full_rescan:
        db.x("DELETE FROM pop3_seen WHERE account=?", (account,))
    _resp, listing, _o = conn.uidl()
    items = []
    for line in listing:
        num, _, uidl = line.decode("ascii", errors="replace").partition(" ")
        if num.isdigit() and uidl:
            items.append((int(num), uidl.strip()))
    seen = {r["uidl"] for r in db.q("SELECT uidl FROM pop3_seen WHERE account=?", (account,))}
    todo = sorted((x for x in items if x[1] not in seen), reverse=True)       # en yeni önce
    cutoff = now_utc() - timedelta(days=first_days)
    own = tracking.own_addresses(db)
    old_streak, done = 0, []
    for i, (num, uidl) in enumerate(todo):
        if old_streak >= 30:
            done += [u for _n, u in todo[i:]]      # bundan eskiler pencere dışında: bir daha taranmaz
            rep.notes.append(f"{len(todo) - i} eski ileti ({first_days} günden önce) taranmadı")
            break
        rep.checked += 1
        try:
            pm = parse_message(_top(conn, num, 0))
        except (poplib.error_proto, OSError):
            raise
        except Exception:
            done.append(uidl)
            continue
        d = parse_iso(pm.date_utc)
        old_streak = old_streak + 1 if (d and d < cutoff) else 0
        if pm.from_addr in own or (pm.kind != "dsn" and tracking.find_match(db, pm).strength == "none"):
            done.append(uidl)
            continue
        raw = _top(conn, num, FULL_LINES)
        _id, created = tracking.store_message(db, paths, raw, source="pop3", account=account, folder="POP3",
                                              direction="in", only_if_matched=True)
        rep.stored += 1 if created else 0
        done.append(uidl)
        if progress and i % 20 == 0:
            progress(i, len(todo))
    now = now_iso()
    with db.tx():
        for u in done:
            db.x("INSERT OR IGNORE INTO pop3_seen(account, uidl, seen_at) VALUES(?,?,?)", (account, u, now))
        db.x("INSERT INTO imap_state(account, folder, uidvalidity, last_uid, synced_at) VALUES(?, 'POP3', 0, 0, ?) "
             "ON CONFLICT(account, folder) DO UPDATE SET synced_at=excluded.synced_at", (account, now))
    return rep
