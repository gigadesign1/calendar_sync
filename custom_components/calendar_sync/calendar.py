"""Calendar entities."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from homeassistant.components.calendar import (
    CalendarEntity,
    CalendarEntityFeature,
    CalendarEvent,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import DOMAIN, NEXT_EVENT_DAYS
from .events import Occurrence, build, changed, is_over, is_series, without
from .hub import CalendarHub, Item

STATUSES = {"confirmed", "tentative"}


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Add one entity per calendar."""
    hub: CalendarHub = hass.data[DOMAIN]
    async_add_entities(SyncCalendar(hub, cal_id) for cal_id in hub.calendars)


def to_event(found: Occurrence) -> CalendarEvent:
    """Home Assistant's form of an event."""
    extra: dict[str, Any] = {}
    if found.status in STATUSES:
        try:
            from homeassistant.components.calendar import CalendarEventStatus  # noqa: PLC0415

            extra["status"] = CalendarEventStatus(found.status)
        except (ImportError, ValueError):
            pass
    return CalendarEvent(
        summary=found.summary,
        start=found.start,
        end=found.end,
        location=found.location,
        description=found.description,
        uid=found.uid,
        recurrence_id=found.recurrence_id,
        **extra,
    )


class SyncCalendar(CoordinatorEntity[CalendarHub], CalendarEntity):
    """One calendar."""

    _attr_supported_features = (
        CalendarEntityFeature.CREATE_EVENT
        | CalendarEntityFeature.DELETE_EVENT
        | CalendarEntityFeature.UPDATE_EVENT
    )

    def __init__(self, hub: CalendarHub, calendar_id: str) -> None:
        super().__init__(hub)
        info = hub.calendars[calendar_id].info
        self._id = calendar_id
        self._attr_name = info.name
        self._attr_unique_id = calendar_id
        self._attr_initial_color = info.color
        self._event: CalendarEvent | None = None
        self._found: Occurrence | None = None
        self._found_in: tuple[Any, ...] = ()

    @property
    def event(self) -> CalendarEvent | None:
        """The current or next event."""
        return self._event

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        await self._find_next()

    @callback
    def _handle_coordinator_update(self) -> None:
        self.coordinator.config_entry.async_create_task(
            self.hass, self._find_and_write(), f"calendar_sync next event {self._attr_name}"
        )

    async def _find_and_write(self) -> None:
        await self._find_next()
        self.async_write_ha_state()

    async def async_update(self) -> None:
        """Asked for by homeassistant.update_entity."""
        await self.coordinator.async_request_refresh()

    async def _find_next(self) -> None:
        start = dt_util.start_of_local_day()
        now, tz = dt_util.now(), dt_util.get_default_time_zone()
        # Nothing to look up while the calendar, the day and the event are still the same.
        source = (self.coordinator.calendars[self._id].read_at, start)
        if source == self._found_in and not (self._found and is_over(self._found, now, tz)):
            return
        found = await self.coordinator.async_occurrences(
            self._id, start, start + timedelta(days=NEXT_EVENT_DAYS)
        )
        upcoming = next((e for e in found if not is_over(e, now, tz)), None)
        self._found, self._found_in = upcoming, source
        self._event = to_event(upcoming) if upcoming else None

    async def async_get_events(
        self, hass: HomeAssistant, start_date: datetime, end_date: datetime
    ) -> list[CalendarEvent]:
        """All events in a period."""
        found = await self.coordinator.async_occurrences(self._id, start_date, end_date)
        return [to_event(e) for e in found]

    async def async_create_event(self, **kwargs: Any) -> None:
        """Add an event."""
        await self.coordinator.async_create(self._id, build(kwargs))

    def _item(self, uid: str) -> Item:
        for item in self.coordinator.items(self._id):
            if any(str(e.get("UID")) == uid for e in item.ical.walk("VEVENT")):
                return item
        raise HomeAssistantError("This event was not found; it may be too old to change here")

    async def async_delete_event(
        self, uid: str, recurrence_id: str | None = None, recurrence_range: str | None = None
    ) -> None:
        """Delete an event, one moment of a series, or the whole series."""
        item = self._item(uid)
        if not recurrence_id or not is_series(item.ical):
            await self.coordinator.async_delete(item)
        elif recurrence_range:
            raise HomeAssistantError(
                "Deleting this and all later events is not supported here; use your calendar app"
            )
        else:
            await self.coordinator.async_replace(item, without(item.ical, recurrence_id))

    async def async_update_event(
        self,
        uid: str,
        event: dict[str, Any],
        recurrence_id: str | None = None,
        recurrence_range: str | None = None,
    ) -> None:
        """Change an event."""
        item = self._item(uid)
        if is_series(item.ical):
            raise HomeAssistantError(
                "Changing a repeating event is not supported here; use your calendar app"
            )
        await self.coordinator.async_replace(item, changed(item.ical, event))
