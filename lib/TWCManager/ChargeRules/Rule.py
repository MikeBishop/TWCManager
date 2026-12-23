"""
A charge rule and the windows it yields.

Windows are naive local datetimes built from a date and a time of day, so a
deadline stays at its wall-clock time across a daylight-saving change; the
window around it is simply an hour shorter or longer that night, so time
between two of them is measured with between().
"""

import datetime
import math
from dataclasses import dataclass
from typing import List, NamedTuple, Optional

DAY = datetime.timedelta(days=1)
# As far as a price forecast reaches, and long enough for a slow circuit
REACH = datetime.timedelta(hours=48)
# The days bitmap's bits, Monday bit 0
DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def between(a: datetime.datetime, b: datetime.datetime) -> datetime.timedelta:
    """The real time from a to b, naive local datetimes, across a clock change."""
    return b.astimezone() - a.astimezone()


def number(value, default=None):
    # A finite float, else default: a hand-edited setting must not raise
    try:
        value = float(value)
    except (TypeError, ValueError):
        return default
    return value if math.isfinite(value) else default


def chargeLimit(value) -> Optional[int]:
    """value as a charge limit, from 50 to 100, else None."""
    value = number(value)
    return round(value) if value is not None and 50 <= value <= 100 else None


@dataclass(frozen=True)
class Rule:
    id: Optional[str]  # None until it is first stored
    timing: str  # "start" | "late" | "cheap"
    fromMinute: Optional[int]  # minutes after local midnight
    toMinute: Optional[int]
    days: int = 0  # weekly bitmap, Monday bit 0
    date: Optional[datetime.date] = None  # once
    car: Optional[str] = None  # VIN; None is every car
    limit: Optional[int] = None  # None is the car's own
    amps: Optional[float] = None  # None is all the install allows
    created: Optional[datetime.datetime] = None
    active: bool = True  # off: kept in the list, does nothing
    overrun: bool = False  # late and cheap: charge on past the deadline
    legacy: bool = False  # the rule the old schedule API owns


class Window(NamedTuple):
    start: datetime.datetime  # naive local
    end: datetime.datetime


def _at(day, minute):
    return datetime.datetime.combine(day, datetime.time(minute // 60, minute % 60))


def _window(rule, day):
    # The day belongs to the anchor, a start rule's start or a late rule's
    # end; the other bound is the nearest such time of day on the far side
    # of it, which with equal ends is a full day away.
    start, end = _at(day, rule.fromMinute or 0), _at(day, rule.toMinute)
    if rule.timing == "start":
        return Window(start, end + DAY * (rule.toMinute <= rule.fromMinute))
    if rule.fromMinute is None:
        return Window(end - REACH, end)
    return Window(start - DAY * (rule.fromMinute >= rule.toMinute), end)


def windows(rule: Rule, now: datetime.datetime) -> List[Window]:
    """Windows with end > now and start <= now + REACH, by end."""
    if not rule.active or rule.toMinute is None:
        return []
    if rule.timing == "start" and rule.fromMinute is None:
        return []
    if rule.date is not None:
        window = _window(rule, rule.date)
        if rule.fromMinute is None and rule.created is not None:
            # Made for one deadline: it may charge from the moment it was made
            window = Window(rule.created, window.end)
        return [window] if window.end > now and window.start <= now + REACH else []
    # No window is longer than REACH, so anchors from a day before today to
    # REACH past the furthest start in view cover every candidate.
    today = now.date()
    found = []
    for offset in range(-1, 2 * REACH.days + 1):
        day = today + offset * DAY
        if not rule.days & (1 << day.weekday()):
            continue
        window = _window(rule, day)
        if window.end > now and window.start <= now + REACH:
            found.append(window)
    return sorted(found, key=lambda w: w.end)


def nextStart(rule: Rule, now: datetime.datetime) -> Optional[datetime.datetime]:
    """The start of rule's window that holds now or comes next, however far
    ahead, or None."""
    if rule.date is not None:
        # In reach when seen from REACH before it ends
        now = max(now, _window(rule, rule.date).end - REACH)
    # A weekly rule recurs within a week, and four reaches span eight days
    for k in range(4):
        found = windows(rule, now + k * REACH)
        if found:
            return found[0].start
    return None


def closed(rule: Rule, now: datetime.datetime) -> bool:
    """Whether rule is once and its window has ended, active or not."""
    return rule.date is not None and _window(rule, rule.date).end <= now


def openingDays(rule: Rule) -> int:
    """The days the window of rule, which has a start time, opens on: a late
    rule's days are its deadline's, and an overnight window opens the evening
    before."""
    if rule.timing == "late" and rule.toMinute <= rule.fromMinute:
        return (rule.days >> 1 | rule.days << 6) & 0x7F
    return rule.days


def legacyRule(settings: dict, limit) -> Optional[Rule]:
    """The rule the old schedule keys describe, id "legacy", or None. It
    takes limit as its own only from 50 to 100."""
    amps = number(settings.get("scheduledAmpsMax"), 0)
    startHour = number(settings.get("scheduledAmpsStartHour"), -1)
    endHour = number(settings.get("scheduledAmpsEndHour"), -1)
    days = int(number(settings.get("scheduledAmpsDaysBitmap"), 0)) & 0x7F
    flex = bool(int(number(settings.get("scheduledAmpsFlexStart"), 0)))
    if amps <= 0 or startHour < 0 or endHour < 0 or not days:
        return None
    fromMinute = round(startHour % 24 * 60) % (24 * 60)
    toMinute = round(endHour % 24 * 60) % (24 * 60)
    # Equal hours are no schedule, not a full day
    if fromMinute == toMinute:
        return None
    timing = "start"
    if flex:
        timing = "late"
        # These days named the day the window opens; a late rule's day is
        # its deadline's, which is the next day when the window crosses midnight.
        if toMinute <= fromMinute:
            days = ((days << 1) | (days >> 6)) & 0x7F
    return Rule(
        id="legacy",
        timing=timing,
        fromMinute=fromMinute,
        toMinute=toMinute,
        days=days,
        limit=chargeLimit(limit),
        amps=amps,
    )


def _minute(data, key):
    value = data.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < 1440:
        raise ValueError(key + " must be minutes after midnight, from 0 to 1439")
    return value


def _isNumber(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _flag(data, key, default):
    value = data.get(key)
    if value is None:
        return default
    if not isinstance(value, bool):
        raise ValueError(key + " must be true or false")
    return value


def fromJSON(data: dict) -> Rule:
    """Raises ValueError with a sentence an installer can act on."""
    if not isinstance(data, dict):
        raise ValueError("A rule must be an object")
    timing = data.get("timing")
    if timing not in ("start", "late", "cheap"):
        raise ValueError("timing must be start, late or cheap")
    fromMinute, toMinute = _minute(data, "from"), _minute(data, "to")
    if timing == "start" and fromMinute is None:
        raise ValueError("A rule that starts at a time needs that time in from")
    if toMinute is None:
        if timing == "start":
            raise ValueError(
                "A rule that starts at a time needs a time to charge until"
            )
        raise ValueError("A rule that finishes by a time needs that time in to")
    days, date = data.get("days"), data.get("date")
    if (days is None) == (date is None):
        raise ValueError("Give a rule either days or a date, not both")
    if days is not None:
        if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= 127:
            raise ValueError("days must be a bitmap of weekdays, from 1 to 127")
    else:
        try:
            date = datetime.date.fromisoformat(date)
        except (TypeError, ValueError):
            raise ValueError("date must be a date such as 2026-12-25") from None
    limit = data.get("limit")
    if limit is not None and not (_isNumber(limit) and chargeLimit(limit)):
        raise ValueError("limit must be a charge limit from 50 to 100")
    amps = data.get("amps")
    if amps is not None and not (_isNumber(amps) and number(amps, 0) > 0):
        raise ValueError("amps must be more than 0")
    car, ruleId = data.get("car"), data.get("id")
    if car is not None and not isinstance(car, str):
        raise ValueError("car must be a VIN")
    if ruleId is not None and not isinstance(ruleId, str):
        raise ValueError("id must be a string")
    created = data.get("created")
    if created is not None:
        try:
            created = datetime.datetime.fromisoformat(created)
        except (TypeError, ValueError):
            raise ValueError(
                "created must be a time such as 2026-12-18T09:00:00"
            ) from None
        if created.tzinfo is not None:
            raise ValueError("created must be a local time with no offset")
    return Rule(
        id=ruleId,
        timing=timing,
        fromMinute=fromMinute,
        toMinute=toMinute,
        days=days or 0,
        date=date,
        car=car,
        limit=None if limit is None else chargeLimit(limit),
        amps=None if amps is None else number(amps),
        created=created,
        active=_flag(data, "active", True),
        # A once rule is for a deadline that matters; a weekly one is routine
        overrun=_flag(data, "overrun", date is not None),
        legacy=_flag(data, "legacy", False),
    )


def toJSON(rule: Rule) -> dict:
    """Keys: id, timing, from, to, days | date, car, limit, amps, active,
    overrun, created, legacy."""
    data = {"id": rule.id, "timing": rule.timing}
    data.update({"from": rule.fromMinute, "to": rule.toMinute})
    if rule.date is None:
        data["days"] = rule.days
    else:
        data["date"] = rule.date.isoformat()
    data.update(
        car=rule.car,
        limit=rule.limit,
        amps=rule.amps,
        active=rule.active,
        overrun=rule.overrun,
        created=rule.created and rule.created.isoformat(),
        legacy=rule.legacy,
    )
    return data
