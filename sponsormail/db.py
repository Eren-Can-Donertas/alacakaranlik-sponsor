"""SQLite bağlantısı, migration'lar, ayarlar ve durum sabitleri."""
from __future__ import annotations

import json
import re
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime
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


SCHEMA_VERSION = len(MIGRATIONS)
REQUIRED_TABLES = ("settings", "institutions", "templates", "drafts", "outbox", "messages")


class SchemaError(Exception):
    """Veritabanı bu sürümün tanımadığı (daha yeni) bir şemada; açılmadı, hiçbir şey değiştirilmedi."""


class MigrationError(Exception):
    """Şema güncellemesi başarısız oldu; transaction geri alındı, veriler eski hâlinde."""


_SENSITIVE_KEY = re.compile(r"pass(word|wd)?\b|password|parola|şifre|sifre|secret|token|api[_-]?key|credential", re.I)


def find_sensitive_key(value, path: str = "") -> str | None:
    """İç içe sözlük/listelerde şifre benzeri bir anahtar varsa yolunu döndürür (ör. 'account.smtp_password')."""
    if isinstance(value, dict):
        for k, v in value.items():
            here = f"{path}.{k}" if path else str(k)
            if _SENSITIVE_KEY.search(str(k)):
                return here
            hit = find_sensitive_key(v, here)
            if hit:
                return hit
    elif isinstance(value, (list, tuple)):
        for i, v in enumerate(value):
            hit = find_sensitive_key(v, f"{path}[{i}]")
            if hit:
                return hit
    return None


def integrity_problems(conn: sqlite3.Connection) -> list[str]:
    """PRAGMA integrity_check + foreign_key_check sonuçları. Boş liste = sağlam."""
    out = []
    rows = [r[0] for r in conn.execute("PRAGMA integrity_check").fetchall()]
    if rows != ["ok"]:
        out += [f"integrity_check: {r}" for r in rows[:20]]
    fk = conn.execute("PRAGMA foreign_key_check").fetchall()
    out += [f"foreign_key_check: tablo {r[0]}, satır {r[1]} -> {r[2]}" for r in fk[:20]]
    return out


def sqlite_backup(src_path: Path | str, dst_path: Path | str) -> None:
    """SQLite'ın çevrimiçi yedekleme API'siyle tutarlı kopya (WAL'daki son kayıtlar dahil)."""
    src = sqlite3.connect(str(src_path), timeout=30)
    dst = sqlite3.connect(str(dst_path))
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


class Database:
    """Her iş parçacığı kendi Database nesnesini (kendi bağlantısını) açar."""

    def __init__(self, path: Path | str, backup_dir: Path | str | None = None):
        self.path = str(path)
        self.backup_dir = Path(backup_dir) if backup_dir else Path(self.path).parent / "yedekler"
        self.migration_backup: Path | None = None
        self.conn = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self._depth = 0
        try:
            self.conn.execute("PRAGMA foreign_keys=ON")
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA busy_timeout=30000")
            self.migrate()
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        try:
            self.conn.close()
        except sqlite3.Error:
            pass

    def schema_version(self) -> int:
        return self.conn.execute("PRAGMA user_version").fetchone()[0]

    def integrity_problems(self) -> list[str]:
        return integrity_problems(self.conn)

    # --- migration -----------------------------------------------------------
    def _has_user_tables(self) -> bool:
        return self.conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' "
                                 "LIMIT 1").fetchone() is not None

    def migrate(self, migrations: list[str] | None = None) -> None:
        """user_version'a göre eksik migration'ları sırayla uygular.

        - Şema bu sürümün bildiğinden YENİYSE açılmaz (SchemaError); veriye dokunulmaz.
        - Var olan bir veritabanı güncellenecekse önce SQLite yedekleme API'siyle kopyası alınır.
        - Her adım ayrı transaction'dır; adımın sonunda (commit'ten ÖNCE) integrity_check ve
          foreign_key_check çalışır. Hata olursa o adım geri alınır ve MigrationError fırlatılır.
        """
        migrations = MIGRATIONS if migrations is None else migrations
        cur = self.schema_version()
        target = len(migrations)
        if cur > target:
            raise SchemaError(f"Veri dosyası daha yeni bir uygulama sürümüyle oluşturulmuş (şema v{cur}); bu sürüm "
                              f"en çok v{target}'i tanıyor. Veriler değiştirilmedi. Uygulamayı güncelleyin: {self.path}")
        if cur == target:
            return
        if cur > 0 or self._has_user_tables():
            problems = self.integrity_problems()
            if problems:
                raise MigrationError("Veritabanı güncellemeden önce bütünlük denetiminden geçemedi; güncelleme "
                                     "yapılmadı: " + "; ".join(problems[:3]))
            self.backup_dir.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            dst = self.backup_dir / f"migration_oncesi_v{cur}_{stamp}_{uuid.uuid4().hex[:6]}.sqlite3"
            tmp = dst.with_name(dst.name + ".part")
            sqlite_backup(self.path, tmp)
            chk = sqlite3.connect(str(tmp))
            try:
                bad = integrity_problems(chk)
            finally:
                chk.close()
            if bad:
                tmp.unlink(missing_ok=True)
                raise MigrationError("Güncelleme öncesi yedek doğrulanamadı; güncelleme yapılmadı: " + "; ".join(bad[:3]))
            tmp.replace(dst)
            self.migration_backup = dst
        for i in range(cur, target):
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                # başka bir bağlantı araya girip uygulamış olabilir
                if self.schema_version() > i:
                    self.conn.execute("ROLLBACK")
                    continue
                for stmt in _split_sql(migrations[i]):
                    self.conn.execute(stmt)
                self.conn.execute(f"PRAGMA user_version={i + 1}")
                problems = self.integrity_problems()
                if problems:
                    raise sqlite3.DatabaseError("bütünlük denetimi: " + "; ".join(problems[:3]))
                self.conn.execute("COMMIT")
            except Exception as e:
                try:
                    self.conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                where = f" Güncelleme öncesi kopya: {self.migration_backup}" if self.migration_backup else ""
                raise MigrationError(f"Veritabanı v{i} → v{i + 1} güncellemesi başarısız oldu ve geri alındı "
                                     f"({type(e).__name__}: {e}). Veriler v{i} hâlinde duruyor.{where}") from e

    # --- transaction ---------------------------------------------------------
    @contextmanager
    def tx(self):
        """BEGIN IMMEDIATE ile yazma transaction'ı. İç içe çağrılar SAVEPOINT kullanır: iç blok hata verirse
        yalnız onun yaptıkları geri alınır; dış blok o hatayı yakalayıp devam etse bile iç bloğun yarım
        kalan yazmaları commit edilmez."""
        if self._depth:
            name = f"sp_{self._depth}"
            self.conn.execute(f"SAVEPOINT {name}")
            self._depth += 1
            try:
                yield self.conn
            except BaseException:
                self.conn.execute(f"ROLLBACK TO {name}")
                self.conn.execute(f"RELEASE {name}")
                raise
            else:
                self.conn.execute(f"RELEASE {name}")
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
        hit = key if _SENSITIVE_KEY.search(key) else find_sensitive_key(value, key)
        if hit:
            raise ValueError(f"Şifre veya erişim anahtarı veritabanına kaydedilemez ({hit}).")
        try:
            from .service import contains_secret
            if contains_secret(json.dumps(value, ensure_ascii=False)):
                raise ValueError(f"Bu oturumun şifresi bir ayarın içinde görünüyor; kaydedilmedi ({key}).")
        except ImportError:
            pass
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
