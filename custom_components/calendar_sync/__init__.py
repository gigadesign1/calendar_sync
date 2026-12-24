"""Calendar Sync: one CalDAV connection for Home Assistant and other integrations."""

from __future__ import annotations

from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_URL, CONF_USERNAME, CONF_VERIFY_SSL, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .const import CONF_INTERVAL, DEFAULT_INTERVAL, DOMAIN, SIGNAL_CHANGED
from .dav import DavAuthError, DavError, DavServer
from .hub import CalendarHub

PLATFORMS = [Platform.CALENDAR]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Connect and read the calendars."""
    data = entry.data
    server = DavServer(
        data[CONF_URL], data[CONF_USERNAME], data[CONF_PASSWORD], data.get(CONF_VERIFY_SSL, True)
    )
    interval = timedelta(minutes=entry.options.get(CONF_INTERVAL, DEFAULT_INTERVAL))
    hub = CalendarHub(hass, entry, server, interval)
    try:
        await hub.async_connect()
    except DavAuthError as err:
        raise ConfigEntryAuthFailed(str(err)) from err
    except DavError as err:
        raise ConfigEntryNotReady(str(err)) from err
    await hub.async_config_entry_first_refresh()
    hass.data[DOMAIN] = hub
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # Keep syncing for the other integrations, also when no calendar entity is in use.
    entry.async_on_unload(hub.async_add_listener(lambda: None))
    entry.async_on_unload(entry.add_update_listener(_reload))
    async_dispatcher_send(hass, SIGNAL_CHANGED)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Stop syncing."""
    if unloaded := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        hass.data.pop(DOMAIN, None)
    return unloaded


async def _reload(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)
