"""Kalıcı gönderim kuyruğu: atomik sahiplenme, hız sınırları, hata sınıfları, belirsiz sonuç yönetimi.

Garanti edilen: aynı kuyruk kaydı için DATA aşamasına İKİ KEZ girilmez (çökme, yeniden başlatma veya
ikinci süreç dahil). Garanti edilmeyen: ağda tam olarak bir kez teslim — bağlantı DATA sırasında
koparsa sonuç 'belirsiz' kalır ve kullanıcı incelemesi gerekir.
"""
from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass
from typing import Callable

from .compose import build_mime, snapshot_hash, snapshot_of, validate_draft, new_message_id
from .db import Database, get_limits, get_profile
from .institutions import is_suppressed, normalize_email, prior_sends, suppress
from .paths import Paths
from .smtp import SendError
from .timeutil import iso_in, now_iso, now_utc, parse_iso, to_iso
from . import tracking

log = logging.getLogger("sponsormail.queue")

ERROR_CLASS_TR = {
    "auth": "Kimlik doğrulama hatası", "policy": "Kota/politika engeli", "recipient": "Alıcı reddedildi",
    "temp": "Geçici sunucu hatası (4xx)", "perm": "Kalıcı sunucu hatası (5xx)", "network": "Ağ hatası",
    "tls": "TLS/sertifika hatası", "uncertain": "Sonuç belirsiz", "blocked": "Gönderim engellendi",
    "bounce": "Geri döndü (DSN)", "interrupted": "Yarıda kesildi",
}


@dataclass
class StepResult:
    status: str               # sent | failed | uncertain | waiting | idle | paused | blocked
    detail: str = ""
    wait: float = 0.0
    outbox_id: int | None = None


def queue_state(db: Database) -> tuple[str, str]:
    return db.get("queue_state", "idle"), db.get("queue_pause_reason", "")


def set_queue_state(db: Database, state: str, reason: str = "") -> None:
    with db.tx():
        db.set("queue_state", state)
        db.set("queue_pause_reason", reason)


def enqueue(db: Database, paths: Paths, draft_ids: list[int], from_email: str) -> tuple[int, list[str]]:
    """Onaylı taslakları kuyruğa alır. Onay snapshot'ı birebir kopyalanır; yeniden onay sorulmaz."""
    ok, errors = 0, []
    from_email = from_email.strip()
    if not from_email:
        return 0, ["Gönderen adresi tanımlı değil (Ayarlar > Posta bağlantısı)."]
    for did in draft_ids:
        with db.tx():
            d = db.one("SELECT d.*, i.name AS inst_name FROM drafts d JOIN institutions i ON i.id=d.institution_id "
                       "WHERE d.id=?", (did,))
            label = f"{d['inst_name'] or d['to_email']}"
            if d["send_status"] != "approved" or not d["approved_hash"]:
                errors.append(f"{label}: taslak onaylı değil")
                continue
            if revalidate := (snapshot_hash(snapshot_of(db, d)) != d["approved_hash"]):
                db.x("UPDATE drafts SET approved_at=NULL, approved_hash=NULL, approval_snapshot=NULL, "
                     "send_status='needs_review', review_note='Onaydan sonra içerik değişti' WHERE id=?", (did,))
                errors.append(f"{label}: onaydan sonra içerik değişmiş, yeniden onay gerekli")
                continue
            err = validate_draft(db, paths, d)
            if err:
                db.x("UPDATE drafts SET send_status='needs_review', review_note=? WHERE id=?", (err, did))
                errors.append(f"{label}: {err}")
                continue
            now = now_iso()
            ex = db.one("SELECT * FROM outbox WHERE draft_id=?", (did,))
            if ex and ex["state"] != "cancelled":
                errors.append(f"{label}: zaten kuyrukta/gönderilmiş")
                continue
            if ex:
                db.x("UPDATE outbox SET state='queued', phase='', snapshot=?, snapshot_hash=?, from_email=?, to_email=?, "
                     "next_attempt_at=NULL, last_error='', last_error_class='', eml_path=NULL, updated_at=? WHERE id=?",
                     (d["approval_snapshot"], d["approved_hash"], from_email, d["to_email"], now, ex["id"]))
            else:
                db.x("INSERT INTO outbox(draft_id, institution_id, message_id, from_email, to_email, snapshot, "
                     "snapshot_hash, state, created_at, updated_at) VALUES(?,?,?,?,?,?,?,'queued',?,?)",
                     (did, d["institution_id"], new_message_id(from_email), from_email, d["to_email"],
                      d["approval_snapshot"], d["approved_hash"], now, now))
            db.x("UPDATE drafts SET send_status='queued', updated_at=? WHERE id=?", (now, did))
            ok += 1
    return ok, errors


def remove_from_queue(db: Database, outbox_id: int, never_again: bool = False) -> str:
    """Bekleyen iletiyi kuyruktan çıkarır. `never_again`: adres bir daha eklenmesin."""
    with db.tx():
        ob = db.one("SELECT * FROM outbox WHERE id=?", (outbox_id,))
        if not ob or ob["state"] not in ("queued", "temp_error"):
            return "Yalnız bekleyen (kuyrukta/geçici hata) iletiler çıkarılabilir"
        db.x("UPDATE outbox SET state='cancelled', updated_at=? WHERE id=?", (now_iso(), outbox_id))
        db.x("UPDATE drafts SET send_status='cancelled', approved_at=NULL, approved_hash=NULL, approval_snapshot=NULL "
             "WHERE id=?", (ob["draft_id"],))
        db.event(ob["institution_id"], "queue", "Kuyruktan çıkarıldı")
        if never_again:
            suppress(db, normalize_email(ob["to_email"]), "Kullanıcı kuyruktan çıkardı: yeniden ekleme")
    return ""


def cancel_all_pending(db: Database) -> int:
    n = 0
    for ob in db.q("SELECT id FROM outbox WHERE state IN ('queued','temp_error')"):
        if not remove_from_queue(db, ob["id"]):
            n += 1
    return n


def recover(db: Database) -> dict:
    """Açılışta (tek örnek kilidi alındıktan sonra) yarıda kalmış gönderimleri güvenli duruma alır.
    DATA başlamışsa: BELİRSİZ (asla otomatik yeniden gönderilmez). Başlamamışsa: kuyruğa geri."""
    res = {"uncertain": 0, "requeued": 0}
    now = now_iso()
    with db.tx():
        for ob in db.q("SELECT * FROM outbox WHERE state='sending'"):
            if ob["phase"] == "data_started":
                db.x("UPDATE outbox SET state='uncertain', lock_token=NULL, last_error_class='uncertain', "
                     "last_error='Gönderim sırasında uygulama kapandı; sunucunun kabul edip etmediği bilinmiyor', "
                     "updated_at=? WHERE id=?", (now, ob["id"]))
                db.x("UPDATE drafts SET send_status='uncertain' WHERE id=?", (ob["draft_id"],))
                db.x("UPDATE send_attempts SET finished_at=?, outcome='uncertain', error_class='interrupted' "
                     "WHERE outbox_id=? AND finished_at IS NULL", (now, ob["id"]))
                db.event(ob["institution_id"], "send", "Gönderim sonucu belirsiz (uygulama yarıda kapandı)")
                res["uncertain"] += 1
            else:
                db.x("UPDATE outbox SET state='queued', phase='', lock_token=NULL, updated_at=? WHERE id=?", (now, ob["id"]))
                db.x("UPDATE drafts SET send_status='queued' WHERE id=?", (ob["draft_id"],))
                db.x("UPDATE send_attempts SET finished_at=?, outcome='interrupted', error_class='interrupted' "
                     "WHERE outbox_id=? AND finished_at IS NULL", (now, ob["id"]))
                res["requeued"] += 1
        state, _ = queue_state(db)
        if state == "running":
            set_queue_state(db, "paused", "Uygulama yeniden başlatıldı. Devam etmek için 'Devam'a basın.")
    return res


def resolve_uncertain(db: Database, outbox_id: int, sent: bool, note: str = "") -> None:
    """Belirsiz sonucu KULLANICI kararıyla (veya Sent klasörü kanıtıyla) çözer."""
    now = now_iso()
    with db.tx():
        ob = db.one("SELECT * FROM outbox WHERE id=? AND state='uncertain'", (outbox_id,))
        if not ob:
            return
        if sent:
            db.x("UPDATE outbox SET state='accepted', accepted_at=COALESCE(accepted_at, ?), server_response=?, "
                 "updated_at=? WHERE id=?", (now, note or "Kullanıcı gönderildiğini doğruladı", now, outbox_id))
            db.x("UPDATE drafts SET send_status='accepted' WHERE id=?", (ob["draft_id"],))
            _mark_contacted(db, ob, now)
            db.event(ob["institution_id"], "send", "Belirsiz gönderim 'gönderildi' olarak çözüldü" +
                     (f" ({note})" if note else ""))
        else:
            db.x("UPDATE outbox SET state='queued', phase='', next_attempt_at=NULL, updated_at=? WHERE id=?",
                 (now, outbox_id))
            db.x("UPDATE drafts SET send_status='queued' WHERE id=?", (ob["draft_id"],))
            db.event(ob["institution_id"], "send", "Belirsiz gönderim kullanıcı kararıyla yeniden kuyruğa alındı")


def _mark_contacted(db: Database, ob, when: str) -> None:
    inst = db.one("SELECT app_status FROM institutions WHERE id=?", (ob["institution_id"],))
    new_status = "awaiting" if inst["app_status"] in ("not_sent", "auto_reply") else inst["app_status"]
    db.x("UPDATE institutions SET app_status=?, last_contact_at=?, updated_at=? WHERE id=?",
         (new_status, when, when, ob["institution_id"]))


def rate_wait(db: Database, now=None) -> tuple[float, str]:
    """Yerel hız tavanlarına göre beklenmesi gereken süre (sn) ve nedeni."""
    now = now or now_utc()
    lim = get_limits(db)
    last = db.one("SELECT MAX(started_at) t FROM send_attempts WHERE data_started=1")["t"]
    waits = []
    if last:
        gap = lim["interval_sec"] - (now - parse_iso(last)).total_seconds()
        if gap > 0:
            waits.append((gap, f"İletiler arası bekleme ({lim['interval_sec']} sn)"))
    for window, key, label in ((3600, "per_hour", "Saatlik"), (86400, "per_day", "Günlük")):
        since = to_iso(now.fromtimestamp(now.timestamp() - window, tz=now.tzinfo))
        rows = db.q("SELECT started_at FROM send_attempts WHERE data_started=1 AND started_at>? ORDER BY started_at",
                    (since,))
        if len(rows) >= lim[key]:
            oldest = parse_iso(rows[len(rows) - lim[key]]["started_at"])
            waits.append((window - (now - oldest).total_seconds() + 1, f"{label} yerel tavan doldu ({lim[key]})"))
    if not waits:
        return 0.0, ""
    return max(waits, key=lambda w: w[0])


class QueueEngine:
    """Tek adımda en çok bir ileti işler. Qt'den bağımsızdır (testlerde doğrudan kullanılır)."""

    def __init__(self, db: Database, paths: Paths, transport_factory: Callable[[], object],
                 clock: Callable = now_utc, after_accept: Callable | None = None):
        self.db, self.paths, self.transport_factory, self.clock = db, paths, transport_factory, clock
        self.after_accept = after_accept
        self.net_failures = 0

    # --- sahiplenme (iki süreç aynı kaydı alamaz) ---
    def _claim(self):
        now = to_iso(self.clock())
        with self.db.tx():
            ob = self.db.one("SELECT * FROM outbox WHERE state='queued' OR (state='temp_error' AND "
                             "(next_attempt_at IS NULL OR next_attempt_at<=?)) ORDER BY id LIMIT 1", (now,))
            if not ob:
                return None, None
            token = uuid.uuid4().hex
            cur = self.db.x("UPDATE outbox SET state='sending', phase='pre_data', lock_token=?, locked_at=?, "
                            "attempts=attempts+1, updated_at=? WHERE id=? AND state IN ('queued','temp_error')",
                            (token, now, now, ob["id"]))
            if cur.rowcount != 1:
                return None, None
            self.db.x("UPDATE drafts SET send_status='sending' WHERE id=?", (ob["draft_id"],))
            att = self.db.x("INSERT INTO send_attempts(outbox_id, started_at) VALUES(?,?)", (ob["id"], now)).lastrowid
            return self.db.one("SELECT * FROM outbox WHERE id=?", (ob["id"],)), att

    def _finish(self, ob, att_id, *, state: str, draft_status: str, outcome: str, error_class: str = "",
                detail: str = "", code: int | None = None, next_attempt: str | None = None,
                accepted: bool = False) -> None:
        now = to_iso(self.clock())
        with self.db.tx():
            self.db.x("UPDATE outbox SET state=?, phase=CASE WHEN ?='queued' THEN '' ELSE phase END, lock_token=NULL, "
                      "last_error_class=?, last_error=?, next_attempt_at=?, updated_at=?, "
                      "accepted_at=CASE WHEN ? THEN ? ELSE accepted_at END, "
                      "server_response=CASE WHEN ? THEN ? ELSE server_response END WHERE id=?",
                      (state, state, error_class, "" if accepted else detail, next_attempt, now,
                       accepted, now, accepted, detail, ob["id"]))
            self.db.x("UPDATE drafts SET send_status=?, updated_at=? WHERE id=?", (draft_status, now, ob["draft_id"]))
            self.db.x("UPDATE send_attempts SET finished_at=?, outcome=?, error_class=?, smtp_code=?, detail=? WHERE id=?",
                      (now, outcome, error_class, code, detail, att_id))
            if accepted:
                _mark_contacted(self.db, ob, now)
                self.db.event(ob["institution_id"], "send",
                              f"Sunucu iletiyi kabul etti ({ob['to_email']}) — teslim/okunma bilgisi değildir")
            elif outcome not in ("requeued",):
                self.db.event(ob["institution_id"], "send",
                              f"{ERROR_CLASS_TR.get(error_class, error_class)}: {detail[:200]}")

    def _pause(self, reason: str) -> None:
        set_queue_state(self.db, "paused", reason)
        log.warning("Kuyruk duraklatıldı: %s", reason)

    def step(self) -> StepResult:
        db = self.db
        state, reason = queue_state(db)
        if state != "running":
            return StepResult("paused" if state == "paused" else "idle", reason)
        wait, why = rate_wait(db, self.clock())
        if wait > 0:
            if not db.one("SELECT 1 FROM outbox WHERE state IN ('queued','temp_error') LIMIT 1"):
                set_queue_state(db, "idle")
                return StepResult("idle", "Kuyruk boş")
            return StepResult("waiting", why, wait)
        ob, att = self._claim()
        if ob is None:
            nxt = db.one("SELECT MIN(next_attempt_at) t FROM outbox WHERE state='temp_error'")["t"]
            if nxt:
                w = max(1.0, (parse_iso(nxt) - self.clock()).total_seconds())
                return StepResult("waiting", "Geçici hata sonrası yeniden deneme bekleniyor", w)
            set_queue_state(db, "idle")
            return StepResult("idle", "Kuyruk boş")

        # --- gönderim öncesi son kontroller (onay snapshot'ı, ekler, engel listesi) ---
        d = db.one("SELECT * FROM drafts WHERE id=?", (ob["draft_id"],))
        block = ""
        if d["approved_hash"] != ob["snapshot_hash"] or snapshot_hash(snapshot_of(db, d)) != ob["snapshot_hash"]:
            block = "Onaylanan içerik ile kuyruk kaydı uyuşmuyor; yeniden onay gerekli"
        elif is_suppressed(db, normalize_email(ob["to_email"])):
            block = "Adres 'yeniden iletişim kurma' listesinde"
        elif d["kind"] == "first" and [p for p in prior_sends(db, normalize_email(ob["to_email"]), ob["id"])]:
            block = "Bu adrese daha önce gönderim yapılmış (mükerrer başvuru engellendi)"
        raw = b""
        if not block:
            try:
                if ob["eml_path"] and (self.paths.data / ob["eml_path"]).is_file():
                    raw = (self.paths.data / ob["eml_path"]).read_bytes()
                else:
                    refs = []
                    snap = json.loads(ob["snapshot"])
                    if snap.get("reply_to"):
                        m = db.one("SELECT refs FROM messages WHERE message_id=?", (snap["reply_to"],))
                        refs = (m["refs"] or "").split() if m else []
                    raw = build_mime(self.paths, snap, from_name=get_profile(db)["full_name"],
                                     from_email=ob["from_email"], message_id=ob["message_id"], references=refs)
                    f = self.paths.sent_archive / f"{ob['id']:06d}_{ob['message_id'].split('@')[0][:12]}.eml"
                    f.write_bytes(raw)
                    db.x("UPDATE outbox SET eml_path=? WHERE id=?", (self.paths.rel(f), ob["id"]))
            except (ValueError, OSError) as e:
                block = str(e)
        if block:
            with db.tx():
                self._finish(ob, att, state="cancelled", draft_status="needs_review", outcome="blocked",
                             error_class="blocked", detail=block)
                db.x("UPDATE drafts SET approved_at=NULL, approved_hash=NULL, approval_snapshot=NULL, review_note=? "
                     "WHERE id=?", (block, ob["draft_id"]))
            return StepResult("blocked", block, outbox_id=ob["id"])

        # --- bağlantı ---
        transport = self.transport_factory()
        try:
            transport.open()
        except SendError as e:
            self._finish(ob, att, state="queued", draft_status="queued", outcome="requeued", error_class=e.cls,
                         detail=e.message, code=e.code)
            if e.cls == "network":
                self.net_failures += 1
                if self.net_failures >= 3:
                    self._pause(f"Ağ hatası üst üste {self.net_failures} kez: {e.message}")
                    return StepResult("paused", e.message)
                return StepResult("waiting", f"Ağ hatası, yeniden denenecek: {e.message}", 30.0 * 2 ** self.net_failures)
            self._pause(f"{ERROR_CLASS_TR.get(e.cls, e.cls)}: {e.message}")
            return StepResult("paused", e.message)
        self.net_failures = 0

        def on_data_start():
            # DATA'dan hemen önce kalıcı işaret: buradan sonra kesinti = belirsiz, asla otomatik tekrar yok
            with db.tx():
                db.x("UPDATE outbox SET phase='data_started' WHERE id=? AND lock_token=?", (ob["id"], ob["lock_token"]))
                db.x("UPDATE send_attempts SET data_started=1 WHERE id=?", (att,))

        try:
            code, resp = transport.send(ob["from_email"], ob["to_email"], raw, on_data_start,
                                        cc=json.loads(ob["snapshot"]).get("cc") or [])
        except SendError as e:
            transport.close()
            return self._handle_error(ob, att, e)
        transport.close()
        self._finish(ob, att, state="accepted", draft_status="accepted", outcome="accepted",
                     detail=f"{code} {resp}", code=code, accepted=True)
        try:
            tracking.store_message(db, self.paths, raw, source="smtp", account=ob["from_email"], direction="out")
        except Exception:
            log.exception("Gönderilen ileti yerel kayda eklenemedi (gönderim etkilenmedi)")
        if self.after_accept:
            try:
                self.after_accept(ob, raw)
            except Exception as e:      # Sent klasörüne yazma hatası gönderimi TEKRARLATMAZ
                db.x("UPDATE outbox SET sent_copy_status=? WHERE id=?", (f"Sent kopyası yazılamadı: {e}"[:300], ob["id"]))
        return StepResult("sent", f"{ob['to_email']}: sunucu kabul etti", outbox_id=ob["id"])

    def _handle_error(self, ob, att, e: SendError) -> StepResult:
        lim = get_limits(self.db)
        attempts = ob["attempts"]
        if e.cls == "uncertain":
            self._finish(ob, att, state="uncertain", draft_status="uncertain", outcome="uncertain",
                         error_class="uncertain", detail=e.message)
            return StepResult("uncertain", e.message, outbox_id=ob["id"])
        if e.cls == "auth":
            self._finish(ob, att, state="queued", draft_status="queued", outcome="requeued", error_class="auth",
                         detail=e.message, code=e.code)
            self._pause(f"Kimlik doğrulama hatası: {e.message}")
            return StepResult("paused", e.message, outbox_id=ob["id"])
        if e.cls == "policy":
            if e.code and e.code >= 500:
                self._finish(ob, att, state="perm_error", draft_status="perm_error", outcome="failed",
                             error_class="policy", detail=e.message, code=e.code)
            else:
                self._finish(ob, att, state="temp_error", draft_status="temp_error", outcome="failed",
                             error_class="policy", detail=e.message, code=e.code,
                             next_attempt=iso_in(e.retry_after or 3600, self.clock()))
            self._pause("Kota/politika engeli — sunucu yanıtı: " + e.message +
                        (f" (sunucunun istediği bekleme: {e.retry_after} sn)" if e.retry_after else ""))
            return StepResult("paused", e.message, outbox_id=ob["id"])
        if e.cls in ("temp", "network"):
            if attempts >= lim["max_attempts"]:
                self._finish(ob, att, state="perm_error", draft_status="perm_error", outcome="failed",
                             error_class=e.cls, detail=f"{e.message} (deneme sınırı: {attempts})", code=e.code)
            else:
                delay = e.retry_after or 300 * attempts
                self._finish(ob, att, state="temp_error", draft_status="temp_error", outcome="failed",
                             error_class=e.cls, detail=e.message, code=e.code,
                             next_attempt=iso_in(delay, self.clock()))
            return StepResult("failed", e.message, outbox_id=ob["id"])
        # recipient / perm / tls
        self._finish(ob, att, state="perm_error", draft_status="perm_error", outcome="failed",
                     error_class=e.cls, detail=e.message, code=e.code)
        return StepResult("failed", e.message, outbox_id=ob["id"])


def queue_counts(db: Database) -> dict:
    c = {r["state"]: r["c"] for r in db.q("SELECT state, COUNT(*) c FROM outbox GROUP BY state")}
    return {k: c.get(k, 0) for k in ("queued", "sending", "accepted", "temp_error", "perm_error", "uncertain", "cancelled")}


def requeue_failed(db: Database, outbox_id: int) -> str:
    """Hatalı iletiyi KULLANICI isteğiyle yeniden kuyruğa alır. Sunucunun kabul ettiği (sonradan geri dönen)
    veya sonucu belirsiz iletiler bu yolla yeniden gönderilemez."""
    with db.tx():
        ob = db.one("SELECT * FROM outbox WHERE id=?", (outbox_id,))
        if not ob or ob["state"] not in ("temp_error", "perm_error"):
            return "Yalnız hatalı iletiler yeniden denenebilir"
        if ob["last_error_class"] == "bounce" or ob["accepted_at"]:
            return "Bu ileti sunucu tarafından kabul edilmişti (sonradan geri döndü); aynı ileti yeniden gönderilmez"
        db.x("UPDATE outbox SET state='queued', phase='', next_attempt_at=NULL, attempts=0, updated_at=? WHERE id=?",
             (now_iso(), outbox_id))
        db.x("UPDATE drafts SET send_status='queued' WHERE id=?", (ob["draft_id"],))
    return ""
