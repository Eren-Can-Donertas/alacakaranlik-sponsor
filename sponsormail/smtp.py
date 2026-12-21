"""SMTP taşıma katmanı: TLS zorunlu gönderim, hata sınıflandırma, bağlantı tanılama, sahte taşıyıcı."""
from __future__ import annotations

import re
import smtplib
import socket
import ssl
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

TLS_MODES = {"starttls": "STARTTLS (587)", "ssl": "SSL/TLS (465)"}


class SendError(Exception):
    """cls: auth | policy | recipient | temp | perm | network | tls | uncertain"""

    def __init__(self, cls: str, message: str, code: int | None = None, retry_after: int | None = None):
        super().__init__(message)
        self.cls, self.message, self.code, self.retry_after = cls, message, code, retry_after


@dataclass
class SmtpConfig:
    host: str = "mail.etu.edu.tr"
    port: int = 587
    tls_mode: str = "starttls"
    username: str = ""
    email: str = ""
    timeout: int = 30

    @classmethod
    def from_account(cls, acc: dict) -> "SmtpConfig":
        return cls(host=acc.get("smtp_host", "mail.etu.edu.tr"), port=int(acc.get("smtp_port", 587)),
                   tls_mode=acc.get("smtp_tls", "starttls"), username=acc.get("username") or acc.get("email", ""),
                   email=acc.get("email", ""))


_POLICY_WORDS = re.compile(r"quota|rate.?limit|too many|limit exceeded|exceeded|throttl|policy|blocked|"
                           r"spam|denied|not permitted|kota|limit|engellen|izin verilm", re.I)
_RETRY = re.compile(r"(\d+)\s*(seconds?|secs?|saniye|minutes?|mins?|dakika|hours?|saat)", re.I)


def _text(resp) -> str:
    if isinstance(resp, bytes):
        resp = resp.decode("utf-8", errors="replace")
    return re.sub(r"\s+", " ", str(resp)).strip()[:500]


def parse_retry_after(text: str) -> int | None:
    m = _RETRY.search(text or "")
    if not m:
        return None
    n, unit = int(m.group(1)), m.group(2).lower()
    if unit.startswith(("min", "dak")):
        n *= 60
    elif unit.startswith(("hour", "saat")):
        n *= 3600
    return max(1, min(n, 24 * 3600))


def classify(code: int, resp) -> SendError:
    """Sunucu yanıtını sınıflandırır (RFC 5321 kodu + RFC 3463 gelişmiş durum kodu + metin)."""
    text = _text(resp)
    msg = f"{code} {text}"
    enh = re.search(r"\b([245])\.(\d{1,3})\.(\d{1,3})\b", text)
    subject = int(enh.group(2)) if enh else None
    detail = int(enh.group(3)) if enh else None
    retry = parse_retry_after(text) if 400 <= code < 500 else None
    if code in (530, 534, 535, 538) or (subject == 7 and detail == 8):
        return SendError("auth", msg, code)
    if subject in (1, 2):
        # adres / posta kutusu sorunları: yalnız bu alıcıyı ilgilendirir
        return SendError("recipient" if code >= 500 else "temp", msg, code, retry)
    if subject == 7 or code == 421 or _POLICY_WORDS.search(text) or (code in (452, 552) and subject is None):
        return SendError("policy", msg, code, retry)
    if 400 <= code < 500:
        return SendError("temp", msg, code, retry)
    return SendError("recipient" if code in (550, 551, 553) else "perm", msg, code)


def tls_context() -> ssl.SSLContext:
    """Sertifika ve ana makine adı doğrulaması AÇIK varsayılan bağlam. Kapatma seçeneği yoktur."""
    ctx = ssl.create_default_context()
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def _cert_summary(sock) -> str:
    try:
        cert = sock.getpeercert()
        subj = dict(x[0] for x in cert.get("subject", ()))
        iss = dict(x[0] for x in cert.get("issuer", ()))
        return (f"{sock.version()} — sertifika: {subj.get('commonName', '?')}, "
                f"veren: {iss.get('organizationName', iss.get('commonName', '?'))}, "
                f"bitiş: {cert.get('notAfter', '?')}")
    except Exception:
        return "TLS kuruldu"


class SmtpTransport:
    """Gerçek SMTP. Kimlik bilgisi yalnız doğrulanmış TLS kurulduktan sonra gönderilir."""

    def __init__(self, cfg: SmtpConfig, password: str):
        self.cfg, self._password = cfg, password
        self.smtp: smtplib.SMTP | None = None

    def open(self) -> None:
        cfg = self.cfg
        if cfg.tls_mode not in TLS_MODES:
            raise SendError("tls", "TLS modu geçersiz; şifresiz bağlantı desteklenmez")
        try:
            if cfg.tls_mode == "ssl":
                self.smtp = smtplib.SMTP_SSL(cfg.host, cfg.port, timeout=cfg.timeout, context=tls_context())
                self.smtp.ehlo()
            else:
                self.smtp = smtplib.SMTP(cfg.host, cfg.port, timeout=cfg.timeout)
                self.smtp.ehlo()
                if not self.smtp.has_extn("starttls"):
                    raise SendError("tls", "Sunucu STARTTLS sunmuyor; kimlik bilgisi gönderilmedi")
                self.smtp.starttls(context=tls_context())
                self.smtp.ehlo()
            if not isinstance(self.smtp.sock, ssl.SSLSocket):
                raise SendError("tls", "TLS kurulamadı; kimlik bilgisi gönderilmedi")
            if not self.smtp.has_extn("auth"):
                raise SendError("auth", "Sunucu AUTH sunmuyor (kimlik doğrulama kapalı olabilir)")
            self.smtp.login(cfg.username, self._password)
        except SendError:
            self.close()
            raise
        except smtplib.SMTPAuthenticationError as e:
            self.close()
            raise SendError("auth", f"{e.smtp_code} {_text(e.smtp_error)}", e.smtp_code)
        except smtplib.SMTPNotSupportedError as e:
            self.close()
            raise SendError("auth", f"Sunucu desteklemiyor: {e}")
        except ssl.SSLCertVerificationError as e:
            self.close()
            raise SendError("tls", f"Sertifika doğrulanamadı: {e.verify_message}")
        except ssl.SSLError as e:
            self.close()
            raise SendError("tls", f"TLS hatası: {e.reason or e}")
        except smtplib.SMTPResponseException as e:
            self.close()
            raise classify(e.smtp_code, e.smtp_error)
        except (smtplib.SMTPException, OSError) as e:
            self.close()
            raise SendError("network", f"Bağlantı hatası: {type(e).__name__}: {e}")

    def send(self, from_email: str, to_email: str, raw: bytes, on_data_start: Callable[[], None],
             cc: list[str] | tuple = ()) -> tuple[int, str]:
        s = self.smtp
        assert s is not None
        try:
            code, resp = s.mail(from_email)
            if code != 250:
                s.rset()
                raise classify(code, resp)
            code, resp = s.rcpt(to_email)
            if code not in (250, 251):
                s.rset()
                err = classify(code, resp)
                if err.cls == "perm":
                    err.cls = "recipient"
                raise err
            for c in cc:
                # takım adresi (CC) reddedilirse ileti gönderilmez ve kuyruk durur: ayar sorunu olabilir
                code, resp = s.rcpt(c)
                if code not in (250, 251):
                    s.rset()
                    raise SendError("policy", f"CC adresi ({c}) sunucu tarafından reddedildi: {code} {_text(resp)}",
                                    code)
        except SendError:
            raise
        except (smtplib.SMTPException, OSError) as e:
            raise SendError("network", f"DATA öncesi bağlantı hatası: {type(e).__name__}: {e}")
        on_data_start()        # bu noktadan sonra kopma = sonuç belirsiz
        try:
            code, resp = s.data(raw)
        except smtplib.SMTPDataError as e:      # sunucu DATA komutunu açıkça reddetti (354 yok)
            raise classify(e.smtp_code, e.smtp_error)
        except (smtplib.SMTPException, OSError) as e:
            raise SendError("uncertain", f"DATA sırasında bağlantı koptu: {type(e).__name__}: {e}")
        if code == 250:
            return code, _text(resp)
        raise classify(code, resp)

    def close(self) -> None:
        if self.smtp is not None:
            try:
                self.smtp.quit()
            except Exception:
                try:
                    self.smtp.close()
                except Exception:
                    pass
            self.smtp = None


class FakeTransport:
    """Demo ve testler için sahte SMTP. Ağa hiç çıkmaz; iletileri bir dizine yazar.
    `script`: alıcı adresi -> davranış ('accept' | 'uncertain' | SendError | callable)."""

    def __init__(self, outdir: Path | None = None, script: dict | None = None, open_error: SendError | None = None):
        self.outdir, self.script, self.open_error = outdir, script or {}, open_error
        self.sent: list[tuple[str, str, bytes]] = []
        self.opened = 0

    def open(self) -> None:
        self.opened += 1
        if self.open_error:
            raise self.open_error

    def send(self, from_email, to_email, raw, on_data_start, cc=()):
        self.last_cc = list(cc)
        beh = self.script.get(to_email.lower(), self.script.get("*", "accept"))
        if to_email.lower().startswith("bounce") and to_email.lower() not in self.script:
            beh = SendError("recipient", "550 5.1.1 User unknown (demo)", 550)
        if callable(beh) and not isinstance(beh, SendError):
            beh = beh(to_email)
        if isinstance(beh, SendError) and beh.cls != "uncertain":
            if getattr(beh, "after_data", False):
                on_data_start()
            raise beh
        on_data_start()
        if beh == "uncertain" or (isinstance(beh, SendError) and beh.cls == "uncertain"):
            raise SendError("uncertain", "DATA sırasında bağlantı koptu (sahte)")
        if beh == "crash":
            raise SystemExit("simüle çökme")
        self.sent.append((from_email, to_email, raw))
        if self.outdir:
            self.outdir.mkdir(parents=True, exist_ok=True)
            (self.outdir / f"{len(list(self.outdir.glob('*.eml'))) + 1:04d}_{to_email}.eml").write_bytes(raw)
        return 250, "2.0.0 OK (sahte SMTP — ağa gönderilmedi)"

    def close(self) -> None:
        pass


# --- bağlantı tanılama ------------------------------------------------------------
@dataclass
class Step:
    name: str
    status: str        # ok | fail | skip | warn
    detail: str


def diagnose_smtp(cfg: SmtpConfig, password: str | None = None) -> list[Step]:
    """Ağ / sunucu yanıtı / TLS sertifikası / kimlik doğrulama adımlarını AYRI raporlar.
    Hiçbir ileti göndermez. Şifre verilmezse kimlik doğrulama adımı atlanır."""
    steps: list[Step] = []
    smtp = None

    def skip_rest(names):
        for n in names:
            steps.append(Step(n, "skip", "Önceki adım başarısız olduğu için denenmedi"))
    try:
        try:
            ip = socket.getaddrinfo(cfg.host, cfg.port, type=socket.SOCK_STREAM)[0][4][0]
            if cfg.tls_mode == "ssl":
                raw = socket.create_connection((cfg.host, cfg.port), timeout=cfg.timeout)
                raw.close()
            steps.append(Step("Ağ bağlantısı", "ok", f"{cfg.host} → {ip}, port {cfg.port} erişilebilir")
                         if cfg.tls_mode == "ssl" else Step("Ağ bağlantısı", "ok", f"{cfg.host} → {ip}"))
        except OSError as e:
            steps.append(Step("Ağ bağlantısı", "fail", f"{cfg.host}:{cfg.port} çözümlenemedi/erişilemedi: {e}"))
            skip_rest(["Sunucu yanıtı", "TLS / sertifika", "Kimlik doğrulama"])
            return steps
        if cfg.tls_mode == "ssl":
            try:
                smtp = smtplib.SMTP_SSL(cfg.host, cfg.port, timeout=cfg.timeout, context=tls_context())
                steps.append(Step("TLS / sertifika", "ok", _cert_summary(smtp.sock)))
            except ssl.SSLCertVerificationError as e:
                steps.append(Step("TLS / sertifika", "fail", f"Sertifika doğrulanamadı: {e.verify_message}"))
                skip_rest(["Sunucu yanıtı", "Kimlik doğrulama"])
                return steps
            except (ssl.SSLError, OSError, smtplib.SMTPException) as e:
                steps.append(Step("TLS / sertifika", "fail", f"TLS bağlantısı kurulamadı: {e}"))
                skip_rest(["Sunucu yanıtı", "Kimlik doğrulama"])
                return steps
            code, resp = smtp.ehlo()
            steps.append(Step("Sunucu yanıtı", "ok" if code == 250 else "fail", f"EHLO → {code} {_text(resp)[:160]}"))
        else:
            try:
                smtp = smtplib.SMTP(cfg.host, cfg.port, timeout=cfg.timeout)
                code, resp = smtp.ehlo()
            except (OSError, smtplib.SMTPException) as e:
                steps.append(Step("Sunucu yanıtı", "fail", f"{cfg.host}:{cfg.port} SMTP yanıtı alınamadı: {e}"))
                skip_rest(["TLS / sertifika", "Kimlik doğrulama"])
                return steps
            steps.append(Step("Sunucu yanıtı", "ok" if code == 250 else "fail",
                              f"EHLO → {code}; uzantılar: {', '.join(sorted(smtp.esmtp_features)) or '-'}"))
            if not smtp.has_extn("starttls"):
                steps.append(Step("TLS / sertifika", "fail", "Sunucu STARTTLS sunmuyor. Şifre gönderilmeyecek."))
                skip_rest(["Kimlik doğrulama"])
                return steps
            try:
                smtp.starttls(context=tls_context())
                smtp.ehlo()
                steps.append(Step("TLS / sertifika", "ok", _cert_summary(smtp.sock)))
            except ssl.SSLCertVerificationError as e:
                steps.append(Step("TLS / sertifika", "fail", f"Sertifika doğrulanamadı: {e.verify_message}. "
                                                               "Doğrulama kapatılamaz."))
                skip_rest(["Kimlik doğrulama"])
                return steps
            except (ssl.SSLError, OSError, smtplib.SMTPException) as e:
                steps.append(Step("TLS / sertifika", "fail", f"STARTTLS başarısız: {e}"))
                skip_rest(["Kimlik doğrulama"])
                return steps
        mechs = smtp.esmtp_features.get("auth", "")
        if not password:
            steps.append(Step("Kimlik doğrulama", "skip",
                              f"Şifre girilmedi; denenmedi. Sunucunun sunduğu yöntemler: {mechs or 'AUTH yok'}"))
            return steps
        if not smtp.has_extn("auth"):
            steps.append(Step("Kimlik doğrulama", "fail", "Sunucu TLS sonrasında AUTH sunmuyor."))
            return steps
        try:
            smtp.login(cfg.username, password)
            steps.append(Step("Kimlik doğrulama", "ok", f"Oturum açıldı ({cfg.username}). İleti gönderilmedi."))
        except smtplib.SMTPAuthenticationError as e:
            steps.append(Step("Kimlik doğrulama", "fail",
                              f"Sunucu reddetti: {e.smtp_code} {_text(e.smtp_error)} "
                              f"(kullanıcı adı/şifre veya kurumsal politika). Yöntemler: {mechs}"))
        except smtplib.SMTPException as e:
            steps.append(Step("Kimlik doğrulama", "fail", f"{type(e).__name__}: {e}"))
        return steps
    finally:
        if smtp is not None:
            try:
                smtp.quit()
            except Exception:
                pass
