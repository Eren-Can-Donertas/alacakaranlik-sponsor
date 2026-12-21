"""İleti kaydı, konuşma eşleştirme, Gmail geçmişi (.mbox/.eml) aktarımı ve görevler."""
from __future__ import annotations

import mailbox
from dataclasses import dataclass, field
from pathlib import Path

from .db import APP_STATUS, Database, get_profile
from .institutions import normalize_email, org_domain, refresh_duplicates
from .mailparse import ParsedMail, norm_subject, parse_message
from .paths import Paths
from .timeutil import now_iso


def own_addresses(db: Database) -> set[str]:
    s = {normalize_email(a) for a in get_profile(db).get("history_accounts", [])}
    acc = db.get("account", {}) or {}
    if acc.get("email"):
        s.add(normalize_email(acc["email"]))
    s.discard("")
    return s


@dataclass
class Match:
    institution_id: int | None = None
    outbox_id: int | None = None
    method: str = ""
    strength: str = "none"       # strong | weak | none


def find_match(db: Database, pm: ParsedMail) -> Match:
    """Gelen iletiyi başvuruya eşleştirir. Konu benzerliği tek başına yalnız ZAYIF eşleşmedir."""
    # 1) DSN: özgün Message-ID
    ids = []
    if pm.kind == "dsn" and pm.dsn_original_id:
        ids.append(pm.dsn_original_id)
    if pm.in_reply_to:
        ids.append(pm.in_reply_to)
    ids += list(reversed(pm.refs))
    for mid in ids:
        ob = db.one("SELECT id, institution_id FROM outbox WHERE lower(message_id)=?", (mid,))
        if ob:
            return Match(ob["institution_id"], ob["id"],
                         "DSN özgün Message-ID" if pm.kind == "dsn" and mid == pm.dsn_original_id
                         else "In-Reply-To/References", "strong")
        m = db.one("SELECT id, institution_id FROM messages WHERE direction='out' AND message_id=?", (mid,))
        if m:
            return Match(m["institution_id"], None, "In-Reply-To/References (geçmiş)", "strong")
    if pm.kind == "dsn":
        if pm.dsn_recipient:
            obs = db.q("SELECT id, institution_id FROM outbox WHERE lower(to_email)=? "
                       "AND state IN ('accepted','uncertain','perm_error')", (pm.dsn_recipient,))
            if len(obs) == 1:
                return Match(obs[0]["institution_id"], obs[0]["id"], "DSN alıcı adresi", "weak")
            insts = db.q("SELECT id FROM institutions WHERE email_norm=?", (pm.dsn_recipient,))
            if len(insts) == 1:
                return Match(insts[0]["id"], None, "DSN alıcı adresi", "weak")
        return Match()
    # 2) gönderen adresi
    if pm.from_addr:
        insts = db.q("SELECT id FROM institutions WHERE email_norm=?", (pm.from_addr,))
        if len(insts) == 1:
            return Match(insts[0]["id"], None, "Gönderen adresi", "strong")
        if len(insts) > 1:
            return Match(insts[0]["id"], None, "Gönderen adresi (birden fazla kayıt)", "weak")
        if db.one("SELECT 1 FROM message_recipients r JOIN messages m ON m.id=r.message_id "
                  "WHERE m.direction='out' AND r.email_norm=?", (pm.from_addr,)):
            return Match(None, None, "Gönderen adresi (geçmiş alıcı)", "strong")
        d = org_domain(pm.from_addr)
        if d:
            insts = db.q("SELECT id FROM institutions WHERE email_norm LIKE ?", ("%@" + d,))
            if insts:
                return Match(insts[0]["id"] if len(insts) == 1 else None, None,
                             f"Aynı alan adı ({d}) — farklı adres", "weak")
    # 3) konu benzerliği — yalnız zayıf
    ns = norm_subject(pm.subject)
    if ns and len(ns) >= 8:
        for ob in db.q("SELECT o.id, o.institution_id, o.snapshot FROM outbox o WHERE o.state IN ('accepted','uncertain')"):
            import json
            if norm_subject(json.loads(ob["snapshot"]).get("subject", "")) == ns:
                return Match(None, None, "Konu benzerliği (kesin değil)", "weak")
        if db.one("SELECT 1 FROM messages WHERE direction='out' AND lower(subject)=?", (ns,)):
            return Match(None, None, "Konu benzerliği (kesin değil)", "weak")
    return Match()


def store_message(db: Database, paths: Paths, raw: bytes, *, source: str, account: str = "",
                  folder: str = "", uidvalidity: int | None = None, uid: int | None = None,
                  direction: str | None = None, only_if_matched: bool = False,
                  pm: ParsedMail | None = None) -> tuple[int | None, bool]:
    """İletiyi (yoksa) kaydeder ve eşleştirir. (id, yeni_mi) döndürür.
    Aynı Message-ID (yoksa hesap/klasör + içerik hash'i) ikinci kez kayıt oluşturmaz."""
    pm = pm or parse_message(raw)
    key = f"mid:{pm.message_id}" if pm.message_id else f"hash:{account}:{folder}:{pm.content_hash}"
    if direction is None:
        own = own_addresses(db)
        lab = pm.labels.lower()
        direction = "out" if (pm.from_addr in own or "sent" in lab or "gönderilmiş" in lab) else "in"
    with db.tx():
        ex = db.one("SELECT id, uid, uidvalidity FROM messages WHERE import_key=?", (key,))
        if ex:
            if uid is not None and (ex["uid"] is None or ex["uidvalidity"] != uidvalidity):
                db.x("UPDATE messages SET folder=?, uidvalidity=?, uid=? WHERE id=?", (folder, uidvalidity, uid, ex["id"]))
            return ex["id"], False
        match = Match()
        inst_id = None
        if direction == "in":
            match = find_match(db, pm)
            if only_if_matched and match.strength == "none":
                return None, False
            inst_id = match.institution_id
        else:
            for a in pm.to_addrs:
                r = db.q("SELECT id FROM institutions WHERE email_norm=?", (a,))
                if len(r) >= 1:
                    inst_id = r[0]["id"]
                    break
        raw_rel = None
        try:
            d = paths.inbox_archive / pm.content_hash[:2]
            d.mkdir(parents=True, exist_ok=True)
            f = d / f"{pm.content_hash}.eml"
            if not f.exists():
                f.write_bytes(raw)
            raw_rel = paths.rel(f)
        except OSError:
            raw_rel = None
        kind = "sent" if direction == "out" else pm.kind
        needs_review = 1 if (direction == "in" and (match.strength == "weak" or inst_id is None)) else 0
        cur = db.x(
            "INSERT INTO messages(direction, account, source, folder, uidvalidity, uid, import_key, message_id, "
            "in_reply_to, refs, from_addr, from_name, to_addrs, subject, date_utc, body_text, body_html, raw_path, "
            "kind, institution_id, outbox_id, match_method, match_strength, needs_review, dsn_recipient, dsn_action, "
            "dsn_status, dsn_original_id, is_new, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (direction, account, source, folder, uidvalidity, uid, key, pm.message_id, pm.in_reply_to,
             " ".join(pm.refs), pm.from_addr, pm.from_name, ", ".join(pm.to_addrs), pm.subject, pm.date_utc,
             pm.body_text, pm.body_html, raw_rel, kind, inst_id, match.outbox_id, match.method,
             match.strength if direction == "in" else ("strong" if inst_id else "none"), needs_review,
             pm.dsn_recipient, pm.dsn_action, pm.dsn_status, pm.dsn_original_id,
             1 if direction == "in" else 0, now_iso()))
        mid = cur.lastrowid
        for a in pm.to_addrs:
            if direction == "out":
                db.x("INSERT OR IGNORE INTO message_recipients(message_id, email_norm) VALUES(?,?)", (mid, a))
        if direction == "in":
            _apply_inbound(db, mid, pm, match)
        elif inst_id:
            _apply_outbound_history(db, inst_id, pm, account)
        return mid, True


def _apply_outbound_history(db: Database, inst_id: int, pm: ParsedMail, account: str) -> None:
    inst = db.one("SELECT * FROM institutions WHERE id=?", (inst_id,))
    sets, vals = [], []
    if inst["app_status"] == "not_sent":
        sets.append("app_status='awaiting'")
    if pm.date_utc and (not inst["last_contact_at"] or inst["last_contact_at"] < pm.date_utc):
        sets.append("last_contact_at=?"); vals.append(pm.date_utc)
    if sets:
        db.x(f"UPDATE institutions SET {', '.join(sets)}, updated_at=? WHERE id=?", (*vals, now_iso(), inst_id))
    db.event(inst_id, "history", f"Geçmiş gönderim kaydı eşleşti ({account or 'hesap belirtilmedi'})")


def _apply_inbound(db: Database, msg_id: int, pm: ParsedMail, match: Match) -> None:
    """Güçlü eşleşmelerde durumları günceller. Zayıf eşleşmeler yalnız incelemeye düşer.
    Hiçbir koşulda 'destek onayı' otomatik yazılmaz."""
    now = now_iso()
    if match.strength != "strong":
        return
    if pm.kind == "dsn":
        # yalnız İLGİLİ tek ileti etkilenir; kampanyanın geri kalanı değil
        if match.outbox_id and pm.dsn_action in ("failed", ""):
            ob = db.one("SELECT * FROM outbox WHERE id=?", (match.outbox_id,))
            if ob and ob["state"] in ("accepted", "uncertain"):
                detail = f"Teslim hatası bildirimi (DSN): {pm.dsn_recipient or ob['to_email']} {pm.dsn_status}".strip()
                db.x("UPDATE outbox SET state='perm_error', last_error_class='bounce', last_error=?, updated_at=? "
                     "WHERE id=?", (detail, now, ob["id"]))
                db.x("UPDATE drafts SET send_status='perm_error', updated_at=? WHERE id=?", (now, ob["draft_id"]))
                db.event(ob["institution_id"], "bounce", detail)
        elif match.institution_id:
            db.event(match.institution_id, "bounce", f"Teslim bildirimi alındı ({pm.dsn_action or 'bilinmiyor'})")
        if match.institution_id:
            db.x("UPDATE institutions SET has_new_reply=1, updated_at=? WHERE id=?", (now, match.institution_id))
        return
    if not match.institution_id:
        return
    inst = db.one("SELECT * FROM institutions WHERE id=?", (match.institution_id,))
    if pm.kind == "auto_reply":
        if inst["app_status"] in ("awaiting", "not_sent"):
            db.x("UPDATE institutions SET app_status='auto_reply', updated_at=? WHERE id=?", (now, inst["id"]))
        db.event(inst["id"], "reply", "Otomatik yanıt alındı")
    else:
        db.x("UPDATE institutions SET has_new_reply=1, updated_at=? WHERE id=?", (now, inst["id"]))
        db.event(inst["id"], "reply", f"Yanıt alındı: {pm.from_addr} — sınıflandırma bekliyor")


def link_message(db: Database, msg_id: int, inst_id: int) -> None:
    """Kullanıcının elle ilişkilendirmesi (farklı adresten gelen yanıt vb.)."""
    with db.tx():
        m = db.one("SELECT * FROM messages WHERE id=?", (msg_id,))
        db.x("UPDATE messages SET institution_id=?, match_method='Elle ilişkilendirildi', match_strength='manual', "
             "needs_review=0 WHERE id=?", (inst_id, msg_id))
        if m["direction"] == "in":
            db.x("UPDATE institutions SET has_new_reply=1, updated_at=? WHERE id=?", (now_iso(), inst_id))
            db.event(inst_id, "reply", f"Yanıt elle ilişkilendirildi: {m['from_addr']}")


def relink_all(db: Database) -> int:
    """Eşleşmemiş kayıtları (ör. liste sonradan yüklendiğinde) yeniden eşleştirir."""
    n = 0
    with db.tx():
        for m in db.q("SELECT m.id, m.account, m.date_utc FROM messages m WHERE m.direction='out' "
                      "AND m.institution_id IS NULL"):
            for r in db.q("SELECT email_norm FROM message_recipients WHERE message_id=?", (m["id"],)):
                inst = db.one("SELECT id FROM institutions WHERE email_norm=?", (r["email_norm"],))
                if inst:
                    db.x("UPDATE messages SET institution_id=?, match_strength='strong' WHERE id=?", (inst["id"], m["id"]))
                    pm = ParsedMail(date_utc=m["date_utc"])
                    _apply_outbound_history(db, inst["id"], pm, m["account"])
                    n += 1
                    break
        for m in db.q("SELECT * FROM messages WHERE direction='in' AND institution_id IS NULL "
                      "AND match_strength!='manual'"):
            pm = ParsedMail(message_id=m["message_id"], in_reply_to=m["in_reply_to"],
                            refs=(m["refs"] or "").split(), from_addr=m["from_addr"], subject=m["subject"],
                            kind=m["kind"], dsn_recipient=m["dsn_recipient"], dsn_action=m["dsn_action"],
                            dsn_status=m["dsn_status"], dsn_original_id=m["dsn_original_id"])
            match = find_match(db, pm)
            if match.institution_id:
                db.x("UPDATE messages SET institution_id=?, outbox_id=?, match_method=?, match_strength=?, "
                     "needs_review=? WHERE id=?",
                     (match.institution_id, match.outbox_id, match.method, match.strength,
                      0 if match.strength == "strong" else 1, m["id"]))
                _apply_inbound(db, m["id"], pm, match)
                n += 1
        refresh_duplicates(db)
    return n


# --- Gmail geçmişi ---------------------------------------------------------------
@dataclass
class HistoryReport:
    out_new: int = 0
    in_new: int = 0
    duplicates: int = 0
    skipped_unrelated: int = 0
    skipped_other: int = 0
    errors: list[str] = field(default_factory=list)

    def summary(self) -> str:
        return (f"{self.out_new} gönderilmiş ileti, {self.in_new} ilgili yanıt eklendi; "
                f"{self.duplicates} zaten kayıtlıydı; {self.skipped_unrelated} ilgisiz gelen ileti ve "
                f"{self.skipped_other} taslak/sohbet atlandı" + (f"; {len(self.errors)} hata" if self.errors else ""))


def _import_raws(db: Database, paths: Paths, raws, account: str, source: str, rep: HistoryReport,
                 progress=None) -> None:
    own = own_addresses(db) | ({normalize_email(account)} if account else set())
    pending_in: list[tuple[bytes, ParsedMail]] = []
    for i, raw in enumerate(raws):
        try:
            pm = parse_message(raw)
        except Exception as e:  # bozuk ileti aktarımı durdurmasın
            rep.errors.append(f"İleti çözülemedi: {type(e).__name__}")
            continue
        lab = pm.labels.lower()
        if ("draft" in lab or "taslak" in lab or "chat" in lab) and "sent" not in lab:
            rep.skipped_other += 1
            continue
        is_out = pm.from_addr in own or "sent" in lab or "gönderilmiş" in lab
        if is_out:
            _id, created = store_message(db, paths, raw, source=source, account=account, direction="out", pm=pm)
            rep.out_new += 1 if created else 0
            rep.duplicates += 0 if created else 1
        else:
            pending_in.append((raw, pm))
        if progress and i % 25 == 0:
            progress(i)
    for raw, pm in pending_in:      # önce gönderilenler, sonra yanıtlar: eşleştirme için
        ex = db.one("SELECT 1 FROM messages WHERE import_key=?",
                    (f"mid:{pm.message_id}" if pm.message_id else f"hash:{account}::{pm.content_hash}",))
        if ex:
            rep.duplicates += 1
            continue
        _id, created = store_message(db, paths, raw, source=source, account=account, direction="in",
                                     only_if_matched=True, pm=pm)
        if created:
            rep.in_new += 1
        else:
            rep.skipped_unrelated += 1


def import_mbox(db: Database, paths: Paths, path: Path, account: str, progress=None) -> HistoryReport:
    rep = HistoryReport()
    box = mailbox.mbox(str(path), create=False)
    try:
        def gen():
            for key in box.iterkeys():
                try:
                    yield box.get_bytes(key)
                except Exception as e:
                    rep.errors.append(f"mbox kaydı okunamadı: {type(e).__name__}")
        _import_raws(db, paths, gen(), account, "mbox", rep, progress)
    finally:
        box.close()
    with db.tx():
        db.x("INSERT INTO import_batches(kind, source_name, row_count, note, created_at) VALUES(?,?,?,?,?)",
             ("mbox", Path(path).name, rep.out_new + rep.in_new, rep.summary(), now_iso()))
    relink_all(db)
    return rep


def import_eml_files(db: Database, paths: Paths, files: list[Path], account: str) -> HistoryReport:
    rep = HistoryReport()

    def gen():
        for f in files:
            try:
                yield Path(f).read_bytes()
            except OSError as e:
                rep.errors.append(f"{Path(f).name}: {e.strerror}")
    _import_raws(db, paths, gen(), account, "eml", rep)
    with db.tx():
        db.x("INSERT INTO import_batches(kind, source_name, row_count, note, created_at) VALUES(?,?,?,?,?)",
             ("eml", f"{len(files)} dosya", rep.out_new + rep.in_new, rep.summary(), now_iso()))
    relink_all(db)
    return rep


def history_stats(db: Database) -> dict:
    """Geçmiş gönderim sayıları yalnız içe aktarılan kayıtlardan hesaplanır."""
    rows = db.q("SELECT account, COUNT(*) c, COUNT(DISTINCT r.email_norm) addrs FROM messages m "
                "JOIN message_recipients r ON r.message_id=m.id "
                "WHERE m.direction='out' AND m.source IN ('mbox','eml') GROUP BY account")
    return {"by_account": [(r["account"] or "(belirtilmedi)", r["c"], r["addrs"]) for r in rows],
            "total_addresses": db.one("SELECT COUNT(DISTINCT r.email_norm) c FROM messages m JOIN message_recipients r "
                                      "ON r.message_id=m.id WHERE m.direction='out' AND m.source IN ('mbox','eml')")["c"],
            "unlinked": db.one("SELECT COUNT(DISTINCT r.email_norm) c FROM messages m JOIN message_recipients r "
                               "ON r.message_id=m.id WHERE m.direction='out' AND m.institution_id IS NULL")["c"]}


def create_institutions_from_history(db: Database, campaign: str) -> int:
    """Geçmişte yazılmış ama listede olmayan adresler için (isim uydurmadan) kurum kaydı açar."""
    n = 0
    now = now_iso()
    own = own_addresses(db)
    with db.tx():
        for r in db.q("SELECT DISTINCT r.email_norm FROM message_recipients r JOIN messages m ON m.id=r.message_id "
                      "WHERE m.direction='out'"):
            e = r["email_norm"]
            if e in own or db.one("SELECT 1 FROM institutions WHERE email_norm=?", (e,)):
                continue
            cur = db.x("INSERT INTO institutions(name, name_norm, email, email_norm, campaign, app_status, "
                       "history_info, created_at, updated_at) VALUES('', '', ?, ?, ?, 'awaiting', ?, ?, ?)",
                       (e, e, campaign, "Geçmiş kayıtlardan oluşturuldu (kurum adı bilinmiyor)", now, now))
            db.event(cur.lastrowid, "history", "Geçmiş gönderim kaydından oluşturuldu")
            n += 1
    relink_all(db)
    return n


# --- görevler ---------------------------------------------------------------------
def add_task(db: Database, inst_id: int | None, kind: str, title: str, due_at: str | None = None,
             message_id: int | None = None) -> int:
    ex = db.one("SELECT id FROM tasks WHERE institution_id IS ? AND kind=? AND title=? AND done=0",
                (inst_id, kind, title))
    if ex:
        if due_at:
            db.x("UPDATE tasks SET due_at=? WHERE id=?", (due_at, ex["id"]))
        return ex["id"]
    return db.x("INSERT INTO tasks(institution_id, message_id, kind, title, due_at, created_at) VALUES(?,?,?,?,?,?)",
                (inst_id, message_id, kind, title, due_at, now_iso())).lastrowid


__all__ = ["APP_STATUS", "store_message", "find_match", "link_message", "relink_all", "import_mbox",
           "import_eml_files", "history_stats", "create_institutions_from_history", "add_task", "own_addresses"]
