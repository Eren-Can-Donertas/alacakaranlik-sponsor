"""Demo verisi: örnek firma listesi ve sahte gelen yanıtlar. Yalnız demo modunda/testlerde kullanılır.

Bütün adresler gerçek dünyada teslim edilemez: `.example` alan adı (RFC 2606) kullanılır. Yazım hatası örneği
`hatali-adres.example.c` adresidir (tek harfli üst düzey alan adları hiçbir zaman atanmaz). Demo modunda ayrıca
netguard ile dış ağ bağlantısı tamamen kapalıdır.
"""
from __future__ import annotations

from email.message import EmailMessage
from email.utils import format_datetime
from pathlib import Path

from .timeutil import now_utc

DEMO_NAME = "Deniz Yılmaz"       # demo modundaki üye; listede 'Deniz' olarak atanmış firmalar ona aittir

DEMO_CSV = """Şirket / kurum;Yetkili;Kurumsal e-posta;Dil;Destek türü;Somut sponsorluk talebi;İlgili ekip;Görevli ekip üyesi;Öncelik;İletişim durumu;Son temas tarihi;Not;Kaynak
Gökay Havacılık (demo);;sponsorluk@gokayhavacilik.example;tr;Aynî / hizmet;PCB üretimi ve elektronik komponent desteği;Elektrik / aviyonik;Deniz;P1;Araştırıldı;;Demo kaydı;https://gokayhavacilik.example
Demir Kompozit (demo);Ayşe Demir;bilgi@demirkompozit.example;tr;Malzeme;Karbon fiber kumaş ve epoksi reçine desteği;Mekanik;Deniz;P1;;;Demo kaydı;
Anadolu Enerji A.Ş. (demo);;kurumsal@anadoluenerji.example;tr;Nakdî;;Sponsorluk / genel;Deniz;P2;;;;
Anadolu Enerji (demo);;ik@anadoluenerji.example;tr;Nakdî;;Sponsorluk / genel;Deniz;P2;;;Aynı firma, farklı adres;
SkyParts Ltd (demo);John Miller;info@skyparts.example;en;In-kind;;Elektrik / aviyonik;Deniz;P3;;;;
Yıldız Teknoloji (demo);;iletisim@yildiztek.example;tr;Ürün;Görev bilgisayarı ve kamera numunesi;Bilgisayar / yazılım;Deniz;P2;;;Otomatik yanıt örneği;
Geri Dönen Adres (demo);;bounce@yokboyle.example;tr;;;;Deniz;5;;;SMTP reddi örneği;
DSN Örneği (demo);;dsn@teslimhatasi.example;tr;;;;Deniz;5;;;Sonradan geri dönen ileti örneği;
Hatalı Adres (demo);;bilgi@hatali-adres.example.c;tr;;;;Deniz;5;;;Yazım hatası örneği;
Adresi Olmayan Firma (demo);;;tr;;;;Deniz;5;;;;
Eski Temas (demo);;info@eskitemas.example;tr;;;;Deniz;4;İlk temas gönderildi;03.10.2026;Daha önce yazıldı;
Yazma Dedi (demo);;info@yazmadedi.example;tr;;;;Deniz;4;Yeniden yazma;;;
Enes'in Firması (demo);;info@enesinfirmasi.example;tr;;;;Enes;2;;;Başka üyeye atanmış örnek;
Sorumlusu Boş (demo);;info@sorumlusuz.example;tr;;;;;3;;;Henüz kimseye atanmamış;
"""


def _mk(frm: str, to: str, subject: str, body: str, *, in_reply_to: str = "", charset: str = "utf-8",
        html: bool = False, headers: dict | None = None, mid: str = "") -> bytes:
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = frm, to, subject
    m["Date"] = format_datetime(now_utc())
    m["Message-ID"] = f"<{mid or __import__('hashlib').sha1((frm + subject + body).encode()).hexdigest()[:16]}@demo.example>"
    if in_reply_to:
        m["In-Reply-To"] = f"<{in_reply_to}>"
        m["References"] = f"<{in_reply_to}>"
    for k, v in (headers or {}).items():
        m[k] = v
    m.set_content(body, subtype="html" if html else "plain", charset=charset)
    return m.as_bytes()


QUOTE = ("\n\n12 Kas 2026 Per, 10:15 tarihinde Deniz Yılmaz şunu yazdı:\n"
         "> Sayın Yetkili,\n> Sizinle özellikle şu konuda iş birliği yapmak isteriz: PCB üretimi.\n"
         "> Sponsorluğunuz onaylanmıştır denirse çok seviniriz.\n")
_SUBJ = "Sponsorluk ve İş Birliği Talebi — TOBB ETÜ Alacakaranlık İHA Takımı (ZİFİR)"


def reply_docs(to: str, in_reply_to: str = "") -> bytes:
    return _mk("Gökay Havacılık Kurumsal İletişim <sponsorluk@gokayhavacilik.example>", to, "Ynt: " + _SUBJ,
               "Sayın Deniz Yılmaz,\n\nTalebinizi değerlendirebilmemiz için proje dosyanızı, ihtiyaç listenizi (BOM) "
               "ve takım tanıtım sunumunuzu tarafımıza iletmenizi rica ederiz.\n\n"
               "İyi çalışmalar,\nGökay Havacılık" + QUOTE, in_reply_to=in_reply_to, charset="iso-8859-9",
               mid="demo-gokay-belge")


def reply_deadline(to: str, in_reply_to: str = "") -> bytes:
    return _mk("Ayşe Demir <bilgi@demirkompozit.example>", to, "RE: " + _SUBJ,
               "<html><head><style>p{color:red}</style><script>alert('x')</script></head><body>"
               "<p>Sayın Yılmaz,</p><p>Talebiniz alınmıştır. Değerlendirme için malzeme ihtiyaç listenizi en geç "
               "<b>25 Kasım 2026</b> tarihine kadar göndermeniz gerekmektedir.</p>"
               "<img src='http://tracker.example/pixel.gif'><p>Saygılarımızla,<br>Demir Kompozit</p>"
               "</body></html>", in_reply_to=in_reply_to, html=True, mid="demo-demir-tarih")


def reply_auto(to: str, in_reply_to: str = "") -> bytes:
    return _mk("iletisim@yildiztek.example", to, "Otomatik yanıt: " + _SUBJ,
               "Merhaba, 20 Kasım'a kadar izindeyim. Döndüğümde e-postanızı yanıtlayacağım.",
               in_reply_to=in_reply_to, headers={"Auto-Submitted": "auto-replied"}, mid="demo-otomatik")


def reply_support(to: str) -> bytes:
    """Farklı adresten (aynı alan adı) gelen açık destek taahhüdü: zayıf eşleşme -> elle ilişkilendirme."""
    return _mk("Genel Müdürlük <genelmudurluk@anadoluenerji.example>", to, "ZİFİR sponsorluk talebiniz hk.",
               "Sayın Yılmaz,\n\nTalebiniz yönetimimizce değerlendirilmiştir. Şirketimiz, ZİFİR projeniz için "
               "tek seferlik 15.000 TL destek sağlamaya karar vermiştir. Sponsorluk sözleşmesi için takım "
               "kaptanınızın iletişim bilgilerini iletebilirsiniz.\n\nBaşarılar dileriz.", mid="demo-destek")


def reply_negative(to: str, in_reply_to: str = "") -> bytes:
    return _mk("John Miller <info@skyparts.example>", to,
               "Re: Sponsorship and Partnership Request — Alacakaranlık UAV Team",
               "Dear Deniz,\n\nThank you for your message. Unfortunately we are unable to offer sponsorship "
               "this year.\n\nBest wishes,\nJohn\n\nOn Thu, 12 Nov 2026 at 10:15, Deniz Yılmaz wrote:\n"
               "> We will support your team would be great to hear.\n", in_reply_to=in_reply_to,
               mid="demo-olumsuz")


def dsn(to: str, failed_rcpt: str, original_message_id: str) -> bytes:
    """RFC 3464 biçiminde teslim hatası bildirimi."""
    import hashlib
    h = hashlib.sha1(original_message_id.encode()).hexdigest()[:16]
    b = "demo-dsn-boundary"
    text = (
        "From: Mail Delivery Subsystem <MAILER-DAEMON@mail.demo.example>\r\n"
        f"To: {to}\r\nSubject: Undelivered Mail Returned to Sender\r\n"
        f"Date: {format_datetime(now_utc())}\r\nMessage-ID: <dsn-{h}@mail.demo.example>\r\n"
        "Auto-Submitted: auto-replied\r\nMIME-Version: 1.0\r\n"
        f'Content-Type: multipart/report; report-type=delivery-status; boundary="{b}"\r\n\r\n'
        f"--{b}\r\nContent-Type: text/plain; charset=utf-8\r\nContent-Transfer-Encoding: 8bit\r\n\r\n"
        f"Iletiniz su aliciya teslim edilemedi: {failed_rcpt}\r\n550 5.1.1 User unknown\r\n"
        f"--{b}\r\nContent-Type: message/delivery-status\r\n\r\n"
        "Reporting-MTA: dns; mail.demo.example\r\n\r\n"
        f"Final-Recipient: rfc822; {failed_rcpt}\r\nAction: failed\r\nStatus: 5.1.1\r\n"
        "Diagnostic-Code: smtp; 550 5.1.1 User unknown\r\n\r\n"
        f"--{b}\r\nContent-Type: text/rfc822-headers\r\n\r\n"
        f"Message-ID: <{original_message_id}>\r\nTo: {failed_rcpt}\r\nSubject: test\r\n\r\n--{b}--\r\n")
    return text.encode("utf-8")


def write_static_samples(outdir: Path, to: str = "uye@demo.example") -> list[Path]:
    """Elle içe aktarılabilecek örnek .eml dosyaları yazar."""
    outdir.mkdir(parents=True, exist_ok=True)
    files = {"1_belge_istegi.eml": reply_docs(to), "2_son_tarih_html.eml": reply_deadline(to),
             "3_otomatik_yanit.eml": reply_auto(to), "4_farkli_adresten_destek_onayi.eml": reply_support(to),
             "5_olumsuz_alintili.eml": reply_negative(to)}
    out = []
    for name, raw in files.items():
        (outdir / name).write_bytes(raw)
        out.append(outdir / name)
    return out


def demo_replies(db, to: str) -> list[bytes]:
    """Demo kuyruğundan 'kabul edilen' iletilere bağlı (In-Reply-To'lu) sahte yanıtlar üretir."""
    def mid(addr):
        r = db.one("SELECT message_id FROM outbox WHERE lower(to_email)=? AND state='accepted'", (addr,))
        return r["message_id"] if r else ""
    raws = [reply_docs(to, mid("sponsorluk@gokayhavacilik.example")), reply_deadline(to, mid("bilgi@demirkompozit.example")),
            reply_auto(to, mid("iletisim@yildiztek.example")), reply_support(to),
            reply_negative(to, mid("info@skyparts.example"))]
    d = mid("dsn@teslimhatasi.example")
    if d:
        raws.append(dsn(to, "dsn@teslimhatasi.example", d))
    return raws
