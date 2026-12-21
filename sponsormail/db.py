"""SQLite bağlantısı, migration'lar, ayarlar ve durum sabitleri."""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from .timeutil import now_iso

# --- Gönderim durumu (taslağın/iletinin teknik durumu) ----------------------
SEND_STATUS = {
    "draft": "Taslak",
    "needs_review": "İnceleme gerekli",
    "approved": "Onaylandı (taslak)",
    "queued": "Kuyrukta",
    "sending": "Gönderiliyor",
    "accepted": "Sunucu kabul etti",
    "temp_error": "Geçici hata",
    "perm_error": "Kalıcı hata / geri döndü",
    "uncertain": "Gönderim sonucu belirsiz",
    "cancelled": "Kuyruktan çıkarıldı",
}

# --- Başvuru durumu (kurumla ilişkinin durumu) -------------------------------
APP_STATUS = {
    "not_sent": "Henüz yazılmadı",
    "awaiting": "Yanıt bekleniyor",
    "auto_reply": "Otomatik yanıt",
    "redirected": "Yönlendirme",
    "docs_requested": "Ek bilgi/belge istendi",
    "in_review": "Değerlendirmede",
    "positive_interest": "Olumlu ilgi / görüşme",
    "support_confirmed": "Sponsor oldu (kesin destek)",
    "negative": "Olumsuz",
    "withdrawn": "Vazgeçildi / yeniden yazma",
}
# Bu durumlardaki kurumlar varsayılan "yeni gönderim" listesinde yer almaz.
APP_STATUS_BLOCKS_FIRST = set(APP_STATUS) - {"not_sent"}
# Bu durumlardaki kurumlara hatırlatma da gönderilmez.
APP_STATUS_BLOCKS_REMINDER = {"negative", "withdrawn", "support_confirmed"}

MIGRATIONS: list[str] = [
    # 1 — ilk şema
    """
    CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);

    CREATE TABLE import_batches (
        id INTEGER PRIMARY KEY, kind TEXT NOT NULL, source_name TEXT, source_sha256 TEXT,
        stored_copy TEXT, row_count INTEGER DEFAULT 0, note TEXT, created_at TEXT NOT NULL);

    CREATE TABLE institutions (
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL DEFAULT '', name_norm TEXT NOT NULL DEFAULT '',
        contact_name TEXT DEFAULT '', contact_title TEXT DEFAULT '',
        email TEXT NOT NULL DEFAULT '', email_norm TEXT NOT NULL DEFAULT '',
        email_warning TEXT DEFAULT '',
        language TEXT NOT NULL DEFAULT 'tr',
        support_type TEXT DEFAULT '', source_url TEXT DEFAULT '', note TEXT DEFAULT '',
        priority INTEGER DEFAULT 0, campaign TEXT NOT NULL DEFAULT '',
        app_status TEXT NOT NULL DEFAULT 'not_sent',
        history_info TEXT DEFAULT '',
        last_contact_at TEXT, followup_at TEXT, deadline_at TEXT,
        dup_review TEXT NOT NULL DEFAULT 'none',      -- none | needs_review | cleared
        dup_reason TEXT DEFAULT '',
        pledge_amount REAL, pledge_currency TEXT, pledge_frequency TEXT, pledge_note TEXT DEFAULT '',
        received_amount REAL, received_currency TEXT,
        has_new_reply INTEGER NOT NULL DEFAULT 0,
        import_batch_id INTEGER REFERENCES import_batches(id),
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
    CREATE INDEX ix_inst_email ON institutions(email_norm);
    CREATE INDEX ix_inst_name ON institutions(name_norm);

    CREATE TABLE institution_events (
        id INTEGER PRIMARY KEY, institution_id INTEGER NOT NULL REFERENCES institutions(id),
        at TEXT NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL);

    CREATE TABLE suppressions (
        email_norm TEXT PRIMARY KEY, reason TEXT NOT NULL, created_at TEXT NOT NULL);

    CREATE TABLE templates (
        id INTEGER PRIMARY KEY, name TEXT NOT NULL, language TEXT NOT NULL,
        kind TEXT NOT NULL DEFAULT 'first',           -- first | reminder | reply
        subject TEXT NOT NULL, body TEXT NOT NULL, builtin INTEGER NOT NULL DEFAULT 0,
        updated_at TEXT NOT NULL);

    CREATE TABLE attachments (
        id INTEGER PRIMARY KEY, rel_path TEXT NOT NULL UNIQUE, filename TEXT NOT NULL,
        size INTEGER NOT NULL, sha256 TEXT NOT NULL, kind TEXT DEFAULT 'diger', added_at TEXT NOT NULL);

    CREATE TABLE drafts (
        id INTEGER PRIMARY KEY,
        institution_id INTEGER NOT NULL REFERENCES institutions(id),
        kind TEXT NOT NULL DEFAULT 'first',           -- first | reminder | reply
        language TEXT NOT NULL DEFAULT 'tr',
        to_email TEXT NOT NULL, subject TEXT NOT NULL, body TEXT NOT NULL,
        source TEXT NOT NULL DEFAULT 'template',      -- template | ai | manual
        base_subject TEXT, base_body TEXT,            -- karşılaştırma için önceki sürüm
        reply_to_message_id TEXT,                     -- yanıt/hatırlatma için In-Reply-To
        review_note TEXT DEFAULT '',
        send_status TEXT NOT NULL DEFAULT 'draft',
        approved_at TEXT, approved_hash TEXT, approval_snapshot TEXT,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
    CREATE INDEX ix_drafts_inst ON drafts(institution_id);

    CREATE TABLE draft_attachments (
        draft_id INTEGER NOT NULL REFERENCES drafts(id) ON DELETE CASCADE,
        attachment_id INTEGER NOT NULL REFERENCES attachments(id),
        PRIMARY KEY (draft_id, attachment_id));

    CREATE TABLE outbox (
        id INTEGER PRIMARY KEY,
        draft_id INTEGER NOT NULL UNIQUE REFERENCES drafts(id),
        institution_id INTEGER NOT NULL REFERENCES institutions(id),
        message_id TEXT NOT NULL UNIQUE,              -- kalıcı Message-ID
        from_email TEXT NOT NULL, to_email TEXT NOT NULL,
        snapshot TEXT NOT NULL, snapshot_hash TEXT NOT NULL,
        state TEXT NOT NULL DEFAULT 'queued',
        phase TEXT NOT NULL DEFAULT '',               -- '' | pre_data | data_started
        attempts INTEGER NOT NULL DEFAULT 0,
        next_attempt_at TEXT, lock_token TEXT, locked_at TEXT,
        last_error_class TEXT DEFAULT '', last_error TEXT DEFAULT '',
        accepted_at TEXT, server_response TEXT DEFAULT '',
        eml_path TEXT, sent_copy_status TEXT DEFAULT '',
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
    CREATE INDEX ix_outbox_state ON outbox(state);

    CREATE TABLE send_attempts (
        id INTEGER PRIMARY KEY, outbox_id INTEGER NOT NULL REFERENCES outbox(id),
        started_at TEXT NOT NULL, finished_at TEXT,
        data_started INTEGER NOT NULL DEFAULT 0,
        outcome TEXT DEFAULT '', error_class TEXT DEFAULT '',
        smtp_code INTEGER, detail TEXT DEFAULT '');
    CREATE INDEX ix_attempts_started ON send_attempts(started_at);

    CREATE TABLE messages (
        id INTEGER PRIMARY KEY,
        direction TEXT NOT NULL,                      -- in | out
        account TEXT NOT NULL DEFAULT '',             -- hangi posta hesabı
        source TEXT NOT NULL,                         -- smtp | imap | mbox | eml | demo
        folder TEXT DEFAULT '', uidvalidity INTEGER, uid INTEGER,
        import_key TEXT NOT NULL UNIQUE,
        message_id TEXT DEFAULT '', in_reply_to TEXT DEFAULT '', refs TEXT DEFAULT '',
        from_addr TEXT DEFAULT '', from_name TEXT DEFAULT '', to_addrs TEXT DEFAULT '',
        subject TEXT DEFAULT '', date_utc TEXT,
        body_text TEXT DEFAULT '', body_html TEXT DEFAULT '', raw_path TEXT,
        kind TEXT NOT NULL DEFAULT 'human',           -- human | auto_reply | dsn | sent
        institution_id INTEGER REFERENCES institutions(id),
        outbox_id INTEGER REFERENCES outbox(id),
        match_method TEXT DEFAULT '', match_strength TEXT DEFAULT 'none', -- strong|weak|manual|none
        needs_review INTEGER NOT NULL DEFAULT 0,
        dsn_recipient TEXT DEFAULT '', dsn_action TEXT DEFAULT '', dsn_status TEXT DEFAULT '',
        dsn_original_id TEXT DEFAULT '',
        ai_status TEXT DEFAULT '', ai_json TEXT, ai_model TEXT DEFAULT '',
        user_category TEXT DEFAULT '',
        is_new INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL);
    CREATE INDEX ix_msg_mid ON messages(message_id);
    CREATE INDEX ix_msg_inst ON messages(institution_id);

    CREATE TABLE message_recipients (
        message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
        email_norm TEXT NOT NULL, PRIMARY KEY (message_id, email_norm));
    CREATE INDEX ix_rcpt_email ON message_recipients(email_norm);

    CREATE TABLE imap_state (
        account TEXT NOT NULL, folder TEXT NOT NULL,
        uidvalidity INTEGER NOT NULL, last_uid INTEGER NOT NULL DEFAULT 0, synced_at TEXT,
        PRIMARY KEY (account, folder));

    CREATE TABLE tasks (
        id INTEGER PRIMARY KEY, institution_id INTEGER REFERENCES institutions(id),
        message_id INTEGER REFERENCES messages(id),
        kind TEXT NOT NULL,                           -- document | deadline | followup
        title TEXT NOT NULL, due_at TEXT, done INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL);
    """,
    # 2 — POP3 için görülen UIDL kayıtları
    """
    CREATE TABLE pop3_seen (
        account TEXT NOT NULL, uidl TEXT NOT NULL, seen_at TEXT NOT NULL,
        PRIMARY KEY (account, uidl));
    """,
    # 3 — sponsorluk listesi alanları: somut talep, sorumlu üye, ilgili ekip, web sitesi, telefon
    """
    ALTER TABLE institutions ADD COLUMN request_text TEXT NOT NULL DEFAULT '';
    ALTER TABLE institutions ADD COLUMN assignee TEXT NOT NULL DEFAULT '';
    ALTER TABLE institutions ADD COLUMN team_area TEXT NOT NULL DEFAULT '';
    ALTER TABLE institutions ADD COLUMN website TEXT NOT NULL DEFAULT '';
    ALTER TABLE institutions ADD COLUMN phone TEXT NOT NULL DEFAULT '';
    """,
]


class Database:
    """Her iş parçacığı kendi Database nesnesini (kendi bağlantısını) açar."""

    def __init__(self, path: Path | str):
        self.path = str(path)
        self.conn = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA busy_timeout=30000")
        self._depth = 0
        self.migrate()

    def close(self) -> None:
        try:
            self.conn.close()
        except sqlite3.Error:
            pass

    # --- migration -----------------------------------------------------------
    def migrate(self) -> None:
        cur = self.conn.execute("PRAGMA user_version").fetchone()[0]
        for i in range(cur, len(MIGRATIONS)):
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                # başka bir bağlantı araya girip uygulamış olabilir
                if self.conn.execute("PRAGMA user_version").fetchone()[0] > i:
                    self.conn.execute("ROLLBACK")
                    continue
                for stmt in _split_sql(MIGRATIONS[i]):
                    self.conn.execute(stmt)
                self.conn.execute(f"PRAGMA user_version={i + 1}")
                self.conn.execute("COMMIT")
            except Exception:
                self.conn.execute("ROLLBACK")
                raise

    # --- transaction ---------------------------------------------------------
    @contextmanager
    def tx(self):
        """BEGIN IMMEDIATE ile yazma transaction'ı (iç içe çağrı güvenli)."""
        if self._depth:
            self._depth += 1
            try:
                yield self.conn
            finally:
                self._depth -= 1
            return
        self.conn.execute("BEGIN IMMEDIATE")
        self._depth = 1
        try:
            yield self.conn
            self.conn.execute("COMMIT")
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise
        finally:
            self._depth = 0

    def q(self, sql: str, params=()) -> list[sqlite3.Row]:
        return self.conn.execute(sql, params).fetchall()

    def one(self, sql: str, params=()) -> sqlite3.Row | None:
        return self.conn.execute(sql, params).fetchone()

    def x(self, sql: str, params=()) -> sqlite3.Cursor:
        return self.conn.execute(sql, params)

    # --- ayarlar (JSON değerli anahtar/değer; ŞİFRE ASLA BURAYA YAZILMAZ) -----
    def get(self, key: str, default=None):
        row = self.one("SELECT value FROM settings WHERE key=?", (key,))
        if row is None:
            return default
        try:
            return json.loads(row["value"])
        except ValueError:
            return default

    def set(self, key: str, value) -> None:
        if "password" in key.lower() or "sifre" in key.lower():
            raise ValueError("Şifre veritabanına kaydedilemez.")
        self.x("INSERT INTO settings(key,value) VALUES(?,?) "
               "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
               (key, json.dumps(value, ensure_ascii=False)))

    def event(self, institution_id: int, kind: str, text: str) -> None:
        self.x("INSERT INTO institution_events(institution_id, at, kind, text) VALUES(?,?,?,?)",
               (institution_id, now_iso(), kind, text))


def _split_sql(script: str) -> list[str]:
    out, buf = [], []
    for line in script.splitlines():
        s = line.split("--")[0].rstrip() if "--" in line else line.rstrip()
        if not s.strip():
            continue
        buf.append(s)
        if s.endswith(";"):
            out.append("\n".join(buf))
            buf = []
    if buf:
        out.append("\n".join(buf))
    return out


DEFAULT_PROFILE = {
    "full_name": "",            # mailleri gönderen üyenin adı soyadı (ilk açılışta sorulur)
    "ekip": "genel",            # bilgisayar | elektrik | mekanik | genel (team.EKIPLER)
    "role": "",                 # isteğe bağlı unvan, ör. "Mekanik Ekip Lideri"
    "phone": "",
    "include_phone": False,
    "campaign": "",             # boşsa takımın kampanya adı kullanılır
    "history_accounts": [],     # eski yazışmaların ait olduğu hesaplar (mükerrer denetimi için)
}

DEFAULT_LIMITS = {"interval_sec": 60, "per_hour": 30, "per_day": 100, "max_attempts": 3}


def get_profile(db: Database) -> dict:
    p = dict(DEFAULT_PROFILE)
    p.update(db.get("profile", {}) or {})
    if not p.get("campaign"):
        from .team import get_team
        p["campaign"] = get_team(db)["campaign"]
    return p


def get_limits(db: Database) -> dict:
    lim = dict(DEFAULT_LIMITS)
    lim.update(db.get("limits", {}) or {})
    return lim
