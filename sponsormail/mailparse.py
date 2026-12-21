"""Ham e-postayı çözme: başlıklar, charset/MIME/HTML, DSN ve otomatik yanıt ayrımı, alıntı temizliği."""
from __future__ import annotations

import email
import hashlib
import html
import re
from dataclasses import dataclass, field
from email import policy
from email.utils import getaddresses, parsedate_to_datetime
from html.parser import HTMLParser

from .timeutil import to_iso


@dataclass
class ParsedMail:
    message_id: str = ""
    in_reply_to: str = ""
    refs: list[str] = field(default_factory=list)
    from_addr: str = ""
    from_name: str = ""
    to_addrs: list[str] = field(default_factory=list)
    to_names: dict[str, str] = field(default_factory=dict)
    subject: str = ""
    date_utc: str | None = None
    body_text: str = ""
    body_html: str = ""
    kind: str = "human"              # human | auto_reply | dsn
    dsn_recipient: str = ""
    dsn_action: str = ""
    dsn_status: str = ""
    dsn_original_id: str = ""
    labels: str = ""
    content_hash: str = ""
    attachment_names: list[str] = field(default_factory=list)


class _HTMLText(HTMLParser):
    _BLOCK = {"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "table", "blockquote"}
    _SKIP = {"script", "style", "head", "title", "noscript"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in self._SKIP:
            self.skip += 1
        elif tag in self._BLOCK:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in self._SKIP and self.skip:
            self.skip -= 1
        elif tag in self._BLOCK:
            self.out.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.out.append(data)


def html_to_text(h: str) -> str:
    """HTML'i düz metne çevirir; script/style atılır, hiçbir uzak kaynak yüklenmez."""
    p = _HTMLText()
    try:
        p.feed(h or "")
        p.close()
    except Exception:
        return re.sub(r"<[^>]+>", " ", html.unescape(h or ""))
    t = "".join(p.out).replace("\xa0", " ")
    t = re.sub(r"[ \t]+", " ", t)
    t = re.sub(r" *\n *", "\n", t)
    return re.sub(r"\n{3,}", "\n\n", t).strip()


def clean_id(v) -> str:
    m = re.search(r"<([^<>\s]+)>", str(v or ""))
    return m.group(1).strip().lower() if m else str(v or "").strip().strip("<>").lower()


def _ids(v) -> list[str]:
    return [x.lower() for x in re.findall(r"<([^<>\s]+)>", str(v or ""))]


def _part_text(part) -> str:
    try:
        return part.get_content()
    except (LookupError, UnicodeError, ValueError, AssertionError):
        raw = part.get_payload(decode=True) or b""
        for enc in ((part.get_content_charset() or "utf-8"), "utf-8", "cp1254", "latin-1"):
            try:
                return raw.decode(enc)
            except (LookupError, UnicodeDecodeError):
                continue
        return raw.decode("utf-8", errors="replace")


def _hdr(msg, name: str) -> str:
    try:
        v = msg.get(name)
    except Exception:
        v = None
    return "" if v is None else str(v)


_AUTO_SUBJECT = re.compile(
    r"^\s*(otomatik (yan[ıi]t|cevap)|automatic reply|auto[- ]?reply|autoreply|out of (the )?office|"
    r"ofis d[ıi][sş][ıi]nda|abwesenheit|i[sş]yeri d[ıi][sş][ıi]nda|izinde)", re.I)
_DSN_FROM = re.compile(r"^(mailer-daemon|postmaster|mail delivery (sub)?system)", re.I)
_DSN_SUBJECT = re.compile(r"(undeliver|delivery status notification|delivery (has )?failed|returned mail|"
                          r"teslim edilemedi|iletilemedi|failure notice|mail delivery failed)", re.I)


def parse_message(raw: bytes) -> ParsedMail:
    msg = email.message_from_bytes(raw, policy=policy.default)
    pm = ParsedMail()
    pm.content_hash = hashlib.sha256(raw).hexdigest()
    pm.message_id = clean_id(_hdr(msg, "Message-ID"))
    pm.in_reply_to = clean_id(_hdr(msg, "In-Reply-To")) if _hdr(msg, "In-Reply-To") else ""
    pm.refs = _ids(_hdr(msg, "References"))
    pm.subject = re.sub(r"\s+", " ", _hdr(msg, "Subject")).strip()
    pm.labels = _hdr(msg, "X-Gmail-Labels")
    frm = getaddresses([_hdr(msg, "From")])
    if frm:
        pm.from_name, pm.from_addr = frm[0][0].strip(), frm[0][1].strip().lower()
    for name, addr in getaddresses([_hdr(msg, "To"), _hdr(msg, "Cc")]):
        a = addr.strip().lower()
        if a and "@" in a and a not in pm.to_addrs:
            pm.to_addrs.append(a)
            if name.strip():
                pm.to_names[a] = name.strip()
    try:
        d = parsedate_to_datetime(_hdr(msg, "Date"))
        pm.date_utc = to_iso(d) if d else None
    except (TypeError, ValueError):
        pm.date_utc = None

    plain, htmls = [], []
    ctype_main = msg.get_content_type()
    is_mdn = ctype_main == "multipart/report" and \
        str(msg.get_param("report-type") or "").lower() == "disposition-notification"
    is_report = ctype_main == "multipart/report" and not is_mdn
    for part in msg.walk():
        ct = part.get_content_type()
        if part.is_multipart() and ct != "message/delivery-status":
            continue
        if ct == "message/delivery-status":
            blocks = part.get_payload()
            if isinstance(blocks, list):
                for b in blocks:
                    fr = _hdr(b, "Final-Recipient") or _hdr(b, "Original-Recipient")
                    if fr:
                        pm.dsn_recipient = fr.split(";", 1)[-1].strip().strip("<>").lower()
                    if _hdr(b, "Action"):
                        pm.dsn_action = _hdr(b, "Action").strip().lower()
                    if _hdr(b, "Status"):
                        pm.dsn_status = _hdr(b, "Status").strip()
            is_report = True
            continue
        if ct == "text/rfc822-headers":
            sub = email.message_from_string(_part_text(part), policy=policy.default)
            pm.dsn_original_id = pm.dsn_original_id or clean_id(_hdr(sub, "Message-ID"))
            continue
        disp = part.get_content_disposition()
        fname = part.get_filename()
        if disp == "attachment" or (fname and ct not in ("text/plain", "text/html")):
            if fname:
                pm.attachment_names.append(str(fname))
            continue
        if ct == "text/plain":
            plain.append(_part_text(part))
        elif ct == "text/html":
            htmls.append(_part_text(part))
    # message/rfc822 ekindeki özgün ileti (DSN)
    for part in msg.walk():
        if part.get_content_type() == "message/rfc822":
            inner = part.get_payload()
            if isinstance(inner, list) and inner:
                pm.dsn_original_id = pm.dsn_original_id or clean_id(_hdr(inner[0], "Message-ID"))

    pm.body_html = "\n".join(htmls)
    pm.body_text = "\n".join(plain).strip() if plain else html_to_text(pm.body_html)
    pm.body_text = pm.body_text.replace("\r\n", "\n")

    # --- tür ayrımı ---
    auto_sub = _hdr(msg, "Auto-Submitted").strip().lower()
    prec = _hdr(msg, "Precedence").strip().lower()
    if is_report or pm.dsn_action or (_DSN_FROM.match(pm.from_addr) or _DSN_FROM.match(pm.from_name or "")) \
            and _DSN_SUBJECT.search(pm.subject):
        pm.kind = "dsn"
        if not pm.dsn_original_id:
            m = re.search(r"Message-ID:\s*<([^<>\s]+)>", pm.body_text, re.I)
            if m:
                pm.dsn_original_id = m.group(1).lower()
        if not pm.dsn_action and _DSN_SUBJECT.search(pm.subject):
            pm.dsn_action = "failed" if not re.search(r"delay|gecik", pm.subject, re.I) else "delayed"
    elif (auto_sub and auto_sub != "no") or prec in ("auto_reply", "auto-reply") \
            or msg.get("X-Autoreply") or msg.get("X-Autorespond") or _AUTO_SUBJECT.search(pm.subject):
        pm.kind = "auto_reply"
    if is_mdn:
        pm.kind = "auto_reply"      # okundu bilgisi (MDN) teslim hatası değildir
    return pm


_QUOTE_MARKERS = [
    re.compile(r"^\s*-{2,}\s*(original message|özgün ileti|orijinal mesaj|orijinal ileti|forwarded message|"
               r"iletilen ileti)\s*-{2,}", re.I),
    re.compile(r"^\s*on .{5,120} wrote:\s*$", re.I),
    re.compile(r"^.{5,160}(tarihinde|tarihli).{0,120}(yazd[ıi]|şunu yazd[ıi]|şunları yazd[ıi]):?\s*$", re.I),
    re.compile(r"^\s*(from|kimden|gönderen)\s*:\s*.+", re.I),
    re.compile(r"^_{8,}\s*$"),
]


def strip_quoted(text: str) -> str:
    """Yanıttaki alıntılanmış önceki iletiyi atar; yalnız gönderenin yeni yazdığı metin kalır."""
    lines = (text or "").replace("\r\n", "\n").split("\n")
    out = []
    for i, ln in enumerate(lines):
        if any(p.match(ln) for p in _QUOTE_MARKERS):
            # "Kimden:" satırı yalnız ardından başka başlık satırı geliyorsa alıntı başlangıcıdır
            if re.match(r"^\s*(from|kimden|gönderen)\s*:", ln, re.I):
                nxt = "\n".join(lines[i + 1:i + 5])
                if not re.search(r"^\s*(sent|to|subject|date|gönderildi|gönderilme|kime|konu|tarih)\s*:", nxt, re.I | re.M):
                    out.append(ln)
                    continue
            break
        if ln.lstrip().startswith(">"):
            continue
        out.append(ln)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()


def norm_ws(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip().lower()


def norm_subject(s: str) -> str:
    t = s or ""
    while True:
        n = re.sub(r"^\s*(re|ynt|yan[ıi]t|cevap|fwd?|ilt|aw|tr)\s*(\[\d+\])?\s*:\s*", "", t, flags=re.I)
        if n == t:
            break
        t = n
    return norm_ws(t)
