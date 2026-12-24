"""When the bot may compute: after 20:30, before the next trading morning (the engine's own rule)."""

from datetime import date, datetime, time, timedelta

from backend.market_time import KST, krx_calendar, session_close


READY = time(20, 35)      # The engine treats today's investor totals as final from 20:30.
LAST_START = time(7, 50)  # A run takes about 20 minutes and must end before 08:20, when the engine stops downloading.


def _weekday_open(local: datetime) -> bool:
    return local.weekday() >= 5 or not LAST_START < local.time() < READY


def _is_session(day: date) -> bool:
    calendar = krx_calendar()
    # Past the calendar's last known year, fall back to weekdays; the engine then finds no new day by itself.
    return calendar.is_session(day.isoformat()) if day <= calendar.last_session.date() else day.weekday() < 5


def next_session(day: date) -> date:
    """The trading day after `day`: the one a result made on `day` is for."""
    day += timedelta(days=1)
    while not _is_session(day):
        day += timedelta(days=1)
    return day


def session_end(day: date) -> datetime:
    if day <= krx_calendar().last_session.date():
        return session_close(day.isoformat())
    return datetime.combine(day, time(15, 30), KST)


def can_run(now: datetime) -> bool:
    return _weekday_open(now.astimezone(KST))


def target_day(now: datetime) -> date:
    """The latest trading day whose data is final at this moment."""
    local = now.astimezone(KST)
    day = local.date() - timedelta(days=local.time() < READY)
    while not _is_session(day):
        day -= timedelta(days=1)
    return day


def next_run(now: datetime, finished: date | None) -> datetime:
    """The next automatic start; `finished` is the last target day already computed."""
    local = now.astimezone(KST)
    if can_run(now) and (finished is None or finished < target_day(now)):
        return local
    day = local.date() + timedelta(days=local.time() >= READY)
    while not _is_session(day):
        day += timedelta(days=1)
    return datetime.combine(day, READY, KST)
