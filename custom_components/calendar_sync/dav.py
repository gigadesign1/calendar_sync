"""Talks to the CalDAV server. Everything here blocks, so run it in an executor."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from functools import wraps
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree as ET

import caldav
from caldav.elements import ical
from caldav.lib.error import AuthorizationError, DAVError, NotFoundError

from .events import differences

_STATE_QUERY = """<?xml version="1.0" encoding="utf-8"?>
<d:propfind xmlns:d="DAV:" xmlns:cs="http://calendarserver.org/ns/">
<d:prop><d:sync-token/><cs:getctag/></d:prop></d:propfind>"""


class DavError(Exception):
    """The calendar server could not be used."""


class DavAuthError(DavError):
    """The server refused the username or password."""


class DavConflict(DavError):
    """The item changed on the server in the meantime."""


@dataclass(frozen=True)
class RawItem:
    """One calendar item exactly as the server stores it."""

    url: str
    data: str


@dataclass(frozen=True)
class CalendarInfo:
    """A calendar on the server."""

    id: str
    name: str
    color: str | None


def _path(url: str) -> str:
    return unquote(urlsplit(str(url)).path).rstrip("/")


def _guard(func):  # type: ignore[no-untyped-def]
    """Turn library and network errors into ours."""

    @wraps(func)
    def wrapper(*args, **kwargs):  # type: ignore[no-untyped-def]
        try:
            return func(*args, **kwargs)
        except AuthorizationError as err:
            raise DavAuthError("The calendar server refused the username or password") from err
        except DAVError as err:
            raise DavError(f"Calendar server error in {func.__name__}: {type(err).__name__}") from err
        except OSError as err:  # requests and niquests errors are OSErrors
            raise DavError(f"Calendar server not reachable: {type(err).__name__}") from err

    return wrapper


class DavServer:
    """The calendars of one account."""

    def __init__(self, url: str, username: str, password: str, verify_ssl: bool = True) -> None:
        self._login = {
            "url": url,
            "username": username,
            "password": password,
            "ssl_verify_cert": verify_ssl,
        }
        self._client: caldav.DAVClient | None = None
        self._calendars: dict[str, caldav.Calendar] = {}
        self._home: str | None = None

    @_guard
    def connect(self) -> list[CalendarInfo]:
        """Find the calendars that hold events."""
        # Made here and not in __init__, because the library then loads more of itself.
        self._client = caldav.DAVClient(**self._login, timeout=30)
        principal = self._client.principal()
        self._home = str(principal.calendar_home_set.url)
        self._calendars = {}
        out = []
        for cal in principal.get_calendars():
            if "VEVENT" not in cal.get_supported_components():
                continue
            if not (name := cal.get_display_name()):
                continue
            color = cal.get_property(ical.CalendarColor())
            if color and color.startswith("#") and len(color) == 9:
                color = color[:7]  # Apple adds an alpha channel
            info = CalendarInfo(str(cal.id), str(name), color)
            self._calendars[info.id] = cal
            out.append(info)
        return out

    @_guard
    def states(self) -> dict[str, str]:
        """One small request that tells per calendar id which version it has."""
        response = self._client.propfind(self._home, _STATE_QUERY, 1)
        root = ET.fromstring(response.raw if isinstance(response.raw, (str, bytes)) else response._raw)  # noqa: S314, SLF001
        by_path = {_path(cal.url): cal_id for cal_id, cal in self._calendars.items()}
        out = {}
        for part in root.iter("{DAV:}response"):
            cal_id = by_path.get(_path(part.findtext("{DAV:}href", "")))
            token = part.findtext(".//{http://calendarserver.org/ns/}getctag") or part.findtext(
                ".//{DAV:}sync-token"
            )
            if cal_id and token:
                out[cal_id] = token
        return out

    @_guard
    def read(self, calendar_id: str, start: datetime, end: datetime) -> list[RawItem]:
        """All items in a period; a repeating item comes back once, with its rule."""
        found = self._calendars[calendar_id].search(start=start, end=end, event=True, expand=False)
        return [RawItem(str(e.url), e.data) for e in found if e.data]

    def _load(self, calendar_id: str, item: RawItem) -> caldav.Event:
        """Fetch an item again; refuse if it is no longer what we saw."""
        event = self._calendars[calendar_id].event_by_url(item.url)
        if fields := differences(item.data, event.data):
            raise DavConflict(f"The item changed in the meantime ({', '.join(sorted(fields))})")
        return event

    @_guard
    def create(self, calendar_id: str, data: str) -> RawItem:
        """Add an item and return it as the server stored it."""
        calendar = self._calendars[calendar_id]
        made = calendar.add_event(data)
        stored = calendar.event_by_url(str(made.url))
        return RawItem(str(stored.url), stored.data)

    @_guard
    def replace(self, calendar_id: str, item: RawItem, data: str) -> None:
        """Change an item."""
        event = self._load(calendar_id, item)
        event.data = data
        event.save()

    @_guard
    def delete(self, calendar_id: str, item: RawItem) -> None:
        """Delete an item."""
        try:
            event = self._load(calendar_id, item)
        except NotFoundError:
            return  # already gone
        event.delete()

