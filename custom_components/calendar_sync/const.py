"""Constants for Calendar Sync."""

from datetime import timedelta

DOMAIN = "calendar_sync"

# Sent (dispatcher) after every change in a calendar, and when the sync has started.
SIGNAL_CHANGED = "calendar_sync_changed"

CONF_INTERVAL = "interval_minutes"

DEFAULT_URL = "https://caldav.icloud.com/"
DEFAULT_INTERVAL = 2

# The part of each calendar that is kept in memory. A request outside it goes to the server.
LOOK_BACK = timedelta(days=130)
LOOK_AHEAD = timedelta(days=400)
# Read everything again now and then, also to move that part along with the date.
FULL_READ = timedelta(hours=6)
# A calendar that does not say whether it changed is read again at most this often.
BLIND_READ = timedelta(minutes=15)
# How far ahead the calendar entity looks for its next event (same as Home Assistant's own).
NEXT_EVENT_DAYS = 7
