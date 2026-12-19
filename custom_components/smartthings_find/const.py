"""Constants for SmartThings Find."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "smartthings_find"

# Config entry data. ``auth_method`` keeps upstream's values: a browser
# Cookie header, or a Samsung Account grant that mints new web sessions.
CONF_AUTH_METHOD: Final = "auth_method"
CONF_COOKIE: Final = "cookie"
CONF_ACCOUNT: Final = "account"
AUTH_METHOD_COOKIE: Final = "cookie"
AUTH_METHOD_ACCOUNT: Final = "samsung_account"

# Options (key names kept compatible with upstream v1.4.x entries).
CONF_UPDATE_INTERVAL: Final = "update_interval"
CONF_KEEPALIVE_INTERVAL: Final = "keepalive_interval"
CONF_ACTIVE_MODE_SMARTTAGS: Final = "active_mode_smarttags"
CONF_ACTIVE_MODE_OTHERS: Final = "active_mode_others"
CONF_ACTIVE_INTERVAL: Final = "active_interval"
CONF_MAX_LOCATION_AGE: Final = "max_location_age"
CONF_ACTIVE_INTERVAL_MAX: Final = "active_interval_max"
CONF_MOVEMENT_THRESHOLD: Final = "movement_threshold"

DEFAULT_UPDATE_INTERVAL: Final = 120
DEFAULT_KEEPALIVE_INTERVAL: Final = 180
DEFAULT_ACTIVE_MODE_SMARTTAGS: Final = False
DEFAULT_ACTIVE_MODE_OTHERS: Final = False
# Minimum time between automatic location requests to the same device.
DEFAULT_ACTIVE_INTERVAL: Final = 300
# Minutes after which the tracker stops reporting a position; 0 keeps it.
DEFAULT_MAX_LOCATION_AGE: Final = 0
# While a device stays put the automatic interval doubles up to this many
# seconds; 0 keeps it fixed at ``active_interval``.
DEFAULT_ACTIVE_INTERVAL_MAX: Final = 0
# Metres a new position must be from the previous one to count as movement.
DEFAULT_MOVEMENT_THRESHOLD: Final = 150

MIN_UPDATE_INTERVAL: Final = 30
MIN_KEEPALIVE_INTERVAL: Final = 60
MIN_ACTIVE_INTERVAL: Final = 60
MIN_MOVEMENT_THRESHOLD: Final = 50
MAX_MOVEMENT_THRESHOLD: Final = 5000

# Consecutive rejected update cycles before asking for a new cookie. A single
# ``Logout`` body is occasionally transient.
AUTH_FAILURES_BEFORE_REAUTH: Final = 3

# Samsung Account sign-in: minimum time between two new web sessions, and
# between two attempts to recover devices a session stopped returning.
SESSION_RENEW_MIN_INTERVAL: Final = 60
DEGRADED_RENEW_INTERVAL: Final = 1800
# New sessions tried for a tag STF stopped returning while the SmartThings
# API still serves it, before it is left to the API.
STF_TAG_RENEW_ATTEMPTS: Final = 3

# With more than one entry: how long a device this entry no longer gets may
# wait for the other entries to update (it may have moved to one of them)
# before it counts as missing.
MOVED_DEVICE_WAIT: Final = 1800

# Delays (seconds) between chkLogin.do attempts while setting up.
SETUP_AUTH_RETRY_DELAYS: Final[tuple[int, ...]] = (2, 5, 15)

# Delays (seconds) between getOperationResult.do polls after a location
# request. The web client waits 30 s for CHECK_CONNECTION_WITH_LOCATION and
# 40 s for CHECK_CONNECTION and LOCATION.
LOCATION_RESULT_POLL_DELAYS: Final[tuple[int, ...]] = (3, 5, 7, 10, 10, 10)

RING_MESSAGE: Final = "Home Assistant is ringing your device!"

SIGNAL_NEW_DEVICES: Final = f"{DOMAIN}_new_devices_{{entry_id}}"
SIGNAL_DEVICE_FORGOTTEN: Final = f"{DOMAIN}_device_forgotten_{{entry_id}}"

REQUEST_PENDING: Final = "pending"
REQUEST_OK: Final = "ok"
REQUEST_TIMEOUT: Final = "timeout"
REQUEST_FAILED: Final = "failed"
