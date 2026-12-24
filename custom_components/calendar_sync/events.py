"""Turns calendar items into events and edits them. No network and no Home Assistant state."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, tzinfo
from typing import Any
from uuid import uuid4

import recurring_ical_events
from icalendar import Calendar as ICal
from icalendar import Event as IEvent
from icalendar import vRecur, vText, vUri


@dataclass(frozen=True)
class Occurrence:
    """One event on one moment, with the fields Home Assistant shows and more."""

    uid: str
    summary: str
    start: datetime | date
    end: datetime | date
    location: str | None
    description: str | None
    url: str | None
    status: str | None
    free: bool  # marked as "free", so it does not block the time
    recurrence_id: str | None

    @property
    def all_day(self) -> bool:
        return not isinstance(self.start, datetime)


def parse(data: str) -> ICal | None:
    """Read one item; None if it is not a usable event."""
    try:
        cal = ICal.from_ical(data)
    except (ValueError, KeyError, IndexError):
        return None
    events = cal.walk("VEVENT")
    if not events or any("DTSTART" not in e for e in events):
        return None
    for event in events:
        _keep_links(event)
    return cal


def _keep_links(event: Any) -> None:
    """Make sure links are written back as they were.

    The library treats Apple's own fields as text and would write "geo:51.9\\,4.4" instead of
    "geo:51.9,4.4", which breaks the map pin.
    """
    for key, value in list(event.items()):
        if isinstance(value, vText) and str(value.params.get("VALUE", "")).upper() == "URI":
            link = vUri(str(value))
            link.params = value.params
            event[key] = link


# What an item says to a person. Servers rewrite the rest, such as time zone tables and
# time stamps, and may do so differently each time they are asked for the same item.
CONTENT = (
    "UID", "SUMMARY", "DESCRIPTION", "LOCATION", "URL", "STATUS", "DTSTART", "DTEND",
    "DURATION", "RRULE", "RDATE", "EXDATE", "RECURRENCE-ID",
)  # fmt: skip


def differences(old: str, new: str) -> set[str]:
    """The names of the fields that really changed between two versions of an item."""
    first, second = parse(old), parse(new)
    if first is None or second is None:
        return set() if first is second and old == new else {"VEVENT"}

    def by_id(cal: ICal) -> dict[str, Any]:
        return {
            _rid(e.decoded("RECURRENCE-ID")) if "RECURRENCE-ID" in e else "": e
            for e in cal.walk("VEVENT")
        }

    ours, theirs = by_id(first), by_id(second)
    if ours.keys() != theirs.keys():
        return {"RECURRENCE-ID"}
    return {
        key
        for moment, event in ours.items()
        for key in CONTENT
        if _plain(event, key) != _plain(theirs[moment], key)
    }


def _plain(event: Any, key: str) -> Any:
    """A field's value without the way it is written."""
    value = event.get(key)
    if value is None:
        return None
    if key in ("DTSTART", "DTEND", "RECURRENCE-ID"):
        moment = event.decoded(key)
        # Zoned times are equal when they are the same moment.
        return moment.astimezone(UTC) if getattr(moment, "tzinfo", None) else moment
    if key in ("EXDATE", "RDATE"):
        lists = value if isinstance(value, list) else [value]
        return sorted(line for item in lists for line in item.to_ical().decode().split(","))
    if key in ("RRULE", "DURATION"):
        return value.to_ical()
    return str(value).replace("\r\n", "\n").strip() or None


def _text(event: Any, key: str) -> str | None:
    value = event.get(key)
    return str(value) if value not in (None, "") else None


def _local(value: datetime | date, tz: tzinfo) -> datetime | date:
    if not isinstance(value, datetime):
        return value
    # A time without a zone counts in the local zone.
    return value.replace(tzinfo=tz) if value.tzinfo is None else value.astimezone(tz)


def _span(event: Any, tz: tzinfo) -> tuple[datetime | date, datetime | date]:
    start = event.decoded("DTSTART")
    if "DTEND" in event:
        end = event.decoded("DTEND")
    elif "DURATION" in event:
        end = start + event.decoded("DURATION")
    else:
        end = start + (timedelta(hours=1) if isinstance(start, datetime) else timedelta(days=1))
    start, end = _local(start, tz), _local(end, tz)
    if not isinstance(start, datetime) and end <= start:
        end = start + timedelta(days=1)
    elif isinstance(start, datetime) and end < start:
        end = start
    return start, end


def _moment(value: datetime | date, tz: tzinfo) -> datetime:
    if isinstance(value, datetime):
        return value
    return datetime(value.year, value.month, value.day, tzinfo=tz)


def occurrences(cal: ICal, start: datetime, end: datetime, tz: tzinfo) -> list[Occurrence]:
    """The moments of an item between start and end; called-off ones are left out."""
    events = cal.walk("VEVENT")
    repeats = len(events) > 1 or any(k in events[0] for k in ("RRULE", "RDATE", "RECURRENCE-ID"))
    found = recurring_ical_events.of(cal).between(start, end) if repeats else events
    out = []
    for event in found:
        if (status := _text(event, "STATUS")) and status.upper() == "CANCELLED":
            continue
        begin, finish = _span(event, tz)
        first, last = _moment(begin, tz), _moment(finish, tz)
        if first >= end or (last <= start and not (first == last and first >= start)):
            continue
        rid = None
        if repeats:
            at = event.decoded("RECURRENCE-ID") if "RECURRENCE-ID" in event else event.decoded("DTSTART")
            rid = _rid(at)
        out.append(
            Occurrence(
                uid=_text(event, "UID") or "",
                summary=_text(event, "SUMMARY") or "",
                start=begin,
                end=finish,
                location=_text(event, "LOCATION"),
                description=_text(event, "DESCRIPTION"),
                url=_text(event, "URL"),
                status=status.lower() if status else None,
                free=(_text(event, "TRANSP") or "").upper() == "TRANSPARENT",
                recurrence_id=rid,
            )
        )
    return out


def sort_key(event: Occurrence, tz: tzinfo) -> float:
    """Order by real time, also when the clocks change."""
    return _moment(event.start, tz).timestamp()


def is_over(event: Occurrence, now: datetime, tz: tzinfo) -> bool:
    return _moment(event.end, tz) <= now


def _rid(value: datetime | date) -> str:
    """A repeat's id: its original start, in UTC if it has a zone."""
    if not isinstance(value, datetime):
        return value.strftime("%Y%m%d")
    if value.tzinfo is None:
        return value.strftime("%Y%m%dT%H%M%S")
    return value.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


FIELDS = {"summary": "SUMMARY", "description": "DESCRIPTION", "location": "LOCATION"}


def _apply(event: IEvent, fields: dict[str, Any]) -> None:
    """Write Home Assistant's event fields into an event and leave its other fields alone."""
    for name, key in FIELDS.items():
        if name not in fields:
            continue
        if key == "LOCATION" and (fields[name] or "") != (_text(event, key) or ""):
            event.pop("X-APPLE-STRUCTURED-LOCATION", None)  # the old map pin no longer fits
        event.pop(key, None)
        if fields[name]:
            event.add(key, fields[name])
    if "dtstart" in fields:
        event.pop("DTSTART", None)
        event.add("DTSTART", fields["dtstart"])
    if "dtend" in fields:
        event.pop("DTEND", None)
        event.pop("DURATION", None)
        event.add("DTEND", fields["dtend"])
    if fields.get("rrule"):
        event.pop("RRULE", None)
        event.add("RRULE", _rrule(fields["rrule"]))
    now = datetime.now(UTC)
    for key in ("DTSTAMP", "LAST-MODIFIED"):
        event.pop(key, None)
        event.add(key, now)


def _rrule(rule: str) -> Any:
    return vRecur.from_ical(rule)


def build(fields: dict[str, Any]) -> str:
    """A new item from Home Assistant's event fields."""
    cal = ICal()
    cal.add("PRODID", "-//Home Assistant//Calendar Sync//EN")
    cal.add("VERSION", "2.0")
    event = IEvent()
    event.add("UID", str(uuid4()).upper())
    _apply(event, fields)
    cal.add_component(event)
    if hasattr(cal, "add_missing_timezones"):
        cal.add_missing_timezones()
    return cal.to_ical().decode()


def is_series(cal: ICal) -> bool:
    return any("RRULE" in e or "RDATE" in e for e in cal.walk("VEVENT"))


def changed(cal: ICal, fields: dict[str, Any]) -> str:
    """The same item with other fields. For a series this changes the whole series."""
    new = deepcopy(cal)
    main = next(e for e in new.walk("VEVENT") if "RECURRENCE-ID" not in e)
    _apply(main, fields)
    main["SEQUENCE"] = int(main.get("SEQUENCE", 0)) + 1
    if hasattr(new, "add_missing_timezones"):
        new.add_missing_timezones()
    return new.to_ical().decode()


def without(cal: ICal, recurrence_id: str) -> str:
    """The same series without one of its moments."""
    new = deepcopy(cal)
    main = next(e for e in new.walk("VEVENT") if "RECURRENCE-ID" not in e)
    first = main.decoded("DTSTART")
    if not isinstance(first, datetime):
        moment: datetime | date = datetime.strptime(recurrence_id[:8], "%Y%m%d").date()  # noqa: DTZ007
    elif recurrence_id.endswith("Z"):
        moment = datetime.strptime(recurrence_id, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
        if first.tzinfo:
            moment = moment.astimezone(first.tzinfo)
    else:
        moment = datetime.strptime(recurrence_id, "%Y%m%dT%H%M%S")  # noqa: DTZ007
    main.add("EXDATE", moment)
    new.subcomponents = [
        c
        for c in new.subcomponents
        if not ("RECURRENCE-ID" in c and _rid(c.decoded("RECURRENCE-ID")) == recurrence_id)
    ]
    main["SEQUENCE"] = int(main.get("SEQUENCE", 0)) + 1
    return new.to_ical().decode()
