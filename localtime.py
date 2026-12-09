"""Ora Moldovei (Europe/Chisinau). În baza de date orele se păstrează în UTC; pe ecran se arată ora locală."""
from datetime import date, datetime, timedelta, timezone

try:
    from zoneinfo import ZoneInfo
    TZ = ZoneInfo("Europe/Chisinau")
except Exception:  # fără baza de fusuri orare: regula UE (+2 iarna, +3 vara)
    TZ = None


def _last_sunday(y, m):
    d = date(y, m + 1, 1) - timedelta(days=1) if m < 12 else date(y, 12, 31)
    return d - timedelta(days=(d.weekday() + 1) % 7)


def _offset(utc):
    start = datetime.combine(_last_sunday(utc.year, 3), datetime.min.time())   # 00:00 UTC
    end = datetime.combine(_last_sunday(utc.year, 10), datetime.min.time())
    return timedelta(hours=3 if start <= utc.replace(tzinfo=None) < end else 2)


def to_local(dt):
    """datetime fără fus orar = UTC → ora Moldovei (fără fus orar)."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    if TZ:
        return dt.astimezone(TZ).replace(tzinfo=None)
    u = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return u + _offset(u)


def now_local():
    return to_local(datetime.now(timezone.utc))


def today_local():
    return now_local().date()
