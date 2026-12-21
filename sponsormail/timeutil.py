"""Zaman yardımcıları: içeride UTC ISO, ekranda Europe/Istanbul GG.AA.YYYY SS:dd."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

IST = ZoneInfo("Europe/Istanbul")
UTC = timezone.utc
_FMT = "%Y-%m-%dT%H:%M:%SZ"


def now_utc() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def to_iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).strftime(_FMT)


def now_iso() -> str:
    return to_iso(now_utc())


def parse_iso(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.strptime(s, _FMT).replace(tzinfo=UTC)
    except ValueError:
        try:
            dt = datetime.fromisoformat(s)
            return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
        except ValueError:
            return None


def display(s: str | None, with_time: bool = True) -> str:
    dt = parse_iso(s)
    if not dt:
        return ""
    loc = dt.astimezone(IST)
    return loc.strftime("%d.%m.%Y %H:%M" if with_time else "%d.%m.%Y")


def parse_user_date(text: str | None) -> str | None:
    """Kullanıcının girdiği tarihi (İstanbul saati) UTC ISO'ya çevirir.
    Kabul edilen: GG.AA.YYYY [SS:dd], YYYY-AA-GG [SS:dd], GG/AA/YYYY."""
    if text is None:
        return None
    if isinstance(text, datetime):
        dt = text if text.tzinfo else text.replace(tzinfo=IST)
        return to_iso(dt)
    if isinstance(text, date):
        return to_iso(datetime(text.year, text.month, text.day, 12, 0, tzinfo=IST))
    t = str(text).strip()
    if not t:
        return None
    for fmt, has_time in (("%d.%m.%Y %H:%M", True), ("%d.%m.%Y", False),
                          ("%Y-%m-%d %H:%M:%S", True), ("%Y-%m-%d %H:%M", True),
                          ("%Y-%m-%d", False), ("%d/%m/%Y", False), ("%Y-%m-%dT%H:%M:%SZ", None)):
        try:
            dt = datetime.strptime(t, fmt)
        except ValueError:
            continue
        if has_time is None:
            return to_iso(dt.replace(tzinfo=UTC))
        if not has_time:
            dt = dt.replace(hour=12)
        return to_iso(dt.replace(tzinfo=IST))
    return None


def iso_in(seconds: float, base: datetime | None = None) -> str:
    return to_iso((base or now_utc()) + timedelta(seconds=seconds))
