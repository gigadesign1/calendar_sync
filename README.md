# Calendar Sync

One CalDAV connection (for example iCloud) for Home Assistant. It replaces the
built-in CalDAV integration and shares what it reads with other integrations, so
your calendar account is logged in to only once.

Compared with the built-in integration:

| | Built-in CalDAV | Calendar Sync |
| --- | --- | --- |
| Checks for changes | every 15 minutes | every 2 minutes, adjustable |
| Add events | yes | yes |
| Change and delete events | no | yes |
| Link (URL) of an event | dropped | kept, for other integrations |

Each check is one small request that asks which calendars changed. Only those
are read again.

## Installation

1. In HACS, open the **three-dot menu -> Custom repositories**, add
   `https://github.com/gigadesign1/calendar_sync` with category **Integration**
   and install **Calendar Sync**. Or copy `custom_components/calendar_sync` to
   `config/custom_components/`.
2. Restart Home Assistant.
3. Go to **Settings -> Devices & Services -> Add Integration -> Calendar Sync**.
   For iCloud use `https://caldav.icloud.com/`, your Apple account email and an
   [app-specific password](https://support.apple.com/en-us/102654).

Every calendar becomes a `calendar.<name>` entity. If the built-in CalDAV
integration still holds those names, the new entities get `_2` behind them.

## Settings

Choose **Configure** on the integration to set how many minutes there are between
two checks (1 to 60, default 2).

## Limits

- A repeating event can't be changed from Home Assistant. You can delete one
  moment or the whole series, but not "this and all later ones". Use your
  calendar app for those.
- Events from 130 days ago up to 400 days ahead are kept in memory. A period
  outside that is read when you open it, but events there can't be changed.
- An event that changed on the server since the last check is not overwritten.
  Try again after the next check.

## For other integrations

List `calendar_sync` under `dependencies` in your manifest.

```python
hub = hass.data.get("calendar_sync")  # look it up each time; a reload replaces it
calendar_id = hub.id_of("Work")
for item in hub.items(calendar_id):   # item.data is the raw text, item.ical the parsed form
    ...
await hub.async_create(calendar_id, ics_text)
await hub.async_replace(item, ics_text)
await hub.async_delete(item)
```

The dispatcher signal `calendar_sync_changed` is sent after every change.
