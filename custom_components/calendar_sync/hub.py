"""The one place that keeps the calendars up to date.

Other integrations (NS CalDAV Trip, SportCity) use this object too. They list
"calendar_sync" under dependencies in their manifest, look the hub up again each time with
hass.data.get("calendar_sync") because a reload replaces it, and listen to the dispatcher
signal "calendar_sync_changed" to hear about changes.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from icalendar import Calendar as ICal

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import BLIND_READ, DOMAIN, FULL_READ, LOOK_AHEAD, LOOK_BACK, SIGNAL_CHANGED
from .dav import CalendarInfo, DavAuthError, DavError, DavServer, RawItem
from .events import Occurrence, occurrences, parse, sort_key

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class Item:
    """A calendar item: the raw text as stored, and the same parsed."""

    calendar_id: str
    raw: RawItem
    ical: ICal

    @property
    def data(self) -> str:
        return self.raw.data


@dataclass
class SyncedCalendar:
    """What we know about one calendar."""

    info: CalendarInfo
    items: list[Item] = field(default_factory=list)
    state: str | None = None  # the server's version of what we read
    read_at: datetime | None = None
    start: datetime | None = None
    end: datetime | None = None


class CalendarHub(DataUpdateCoordinator[None]):
    """Asks the server what changed and reads only the calendars that did."""

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, server: DavServer, interval: timedelta
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=interval,
        )
        self._server = server
        self._lock = asyncio.Lock()  # the CalDAV client is not safe to use twice at once
        self.calendars: dict[str, SyncedCalendar] = {}

    # --- for other integrations -------------------------------------------------

    @property
    def names(self) -> dict[str, str]:
        """Calendar id -> name."""
        return {cal_id: cal.info.name for cal_id, cal in self.calendars.items()}

    def id_of(self, name: str) -> str | None:
        """The id of the calendar with this name."""
        return next((cal_id for cal_id, n in self.names.items() if n == name), None)

    def items(self, calendar_id: str | None = None) -> list[Item]:
        """All items in memory, of one calendar or of all. A series is one item."""
        if calendar_id is not None:
            return list(self.calendars[calendar_id].items)
        return [item for cal in self.calendars.values() for item in cal.items]

    async def async_create(self, calendar_id: str, data: str) -> Item:
        """Add an item; returns it as the server stored it."""
        raw = await self._write(calendar_id, self._server.create, calendar_id, data)
        if not (cal := parse(raw.data)):
            raise HomeAssistantError("The new calendar item could not be read back")
        return Item(calendar_id, raw, cal)

    async def async_replace(self, item: Item, data: str) -> None:
        """Change an item, unless it changed on the server since we read it."""
        await self._write(item.calendar_id, self._server.replace, item.calendar_id, item.raw, data)

    async def async_delete(self, item: Item) -> None:
        """Delete an item, unless it changed on the server since we read it."""
        await self._write(item.calendar_id, self._server.delete, item.calendar_id, item.raw)

    # --- for the calendar entities ------------------------------------------------

    async def async_occurrences(
        self, calendar_id: str, start: datetime, end: datetime
    ) -> list[Occurrence]:
        """All events in a period, in order."""
        cal = self.calendars[calendar_id]
        items = cal.items
        if not (cal.start and cal.end and cal.start <= start and end <= cal.end):
            try:
                async with self._lock:
                    items = await self.hass.async_add_executor_job(
                        self._read_items, calendar_id, start, end
                    )
            except DavError as err:
                raise HomeAssistantError(str(err)) from err
        return await self.hass.async_add_executor_job(_expand, items, start, end)

    # --- the sync itself ------------------------------------------------------------

    async def async_connect(self) -> None:
        """Find the calendars. Raises DavError."""
        infos = await self.hass.async_add_executor_job(self._server.connect)
        self.calendars = {i.id: SyncedCalendar(i) for i in infos}

    def _read_items(self, calendar_id: str, start: datetime, end: datetime) -> list[Item]:
        out = []
        for raw in self._server.read(calendar_id, start, end):
            if cal := parse(raw.data):
                out.append(Item(calendar_id, raw, cal))
            else:
                _LOGGER.debug("Skipped a calendar item that could not be read")
        return out

    async def _async_update_data(self) -> None:
        try:
            async with self._lock:
                changed = await self._sync()
        except DavAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except DavError as err:
            raise UpdateFailed(str(err)) from err
        if changed:
            self._tell_others()

    async def _sync(self, only: str | None = None) -> bool:
        """Read what changed. Returns whether anything did."""
        states = await self.hass.async_add_executor_job(self._server.states)
        now = dt_util.utcnow()
        changed = False
        for cal_id, cal in self.calendars.items():
            state = states.get(cal_id)
            age = now - cal.read_at if cal.read_at else None
            if only != cal_id and age is not None and age < FULL_READ:
                if state is not None and state == cal.state:
                    continue
                if state is None and age < BLIND_READ:
                    continue
            start, end = now - LOOK_BACK, now + LOOK_AHEAD
            items = await self.hass.async_add_executor_job(self._read_items, cal_id, start, end)
            before = {i.raw.url: i.raw.data for i in cal.items}
            changed = changed or before != {i.raw.url: i.raw.data for i in items}
            # Keep the version from before the read: a change during it is then seen next time.
            cal.items, cal.state, cal.read_at, cal.start, cal.end = items, state, now, start, end
        return changed

    async def _write(self, calendar_id: str, job: Callable, *args: object):  # noqa: ANN202
        """Do one change and read that calendar again."""
        try:
            async with self._lock:
                result = await self.hass.async_add_executor_job(job, *args)
                try:
                    await self._sync(only=calendar_id)
                except DavError as err:  # the change itself worked; the next sync catches up
                    _LOGGER.debug("Reading back after a change failed: %s", err)
        except DavError as err:
            raise HomeAssistantError(str(err)) from err
        self.async_update_listeners()
        self._tell_others()
        return result

    @callback
    def _tell_others(self) -> None:
        async_dispatcher_send(self.hass, SIGNAL_CHANGED)


def _expand(items: list[Item], start: datetime, end: datetime) -> list[Occurrence]:
    tz = dt_util.get_default_time_zone()
    out = []
    for item in items:
        try:
            out.extend(occurrences(item.ical, start, end, tz))
        except Exception:  # noqa: BLE001 - one odd item must not hide the rest
            _LOGGER.warning("Skipped a calendar item with an unusable date or rule")
            _LOGGER.debug("Details", exc_info=True)
    out.sort(key=lambda event: sort_key(event, tz))
    return out
