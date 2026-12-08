"""Constants for the ipTIME Tracker integration."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "iptime_tracker"

# Each tracked phone is a config subentry holding its name and MAC addresses.
SUBENTRY_DEVICE: Final = "device"

CONF_MACS: Final = "macs"
CONF_TRACKED_DEVICES: Final = "tracked_devices"
CONF_MANUAL_MACS: Final = "manual_macs"
CONF_CONSIDER_HOME: Final = "consider_home"
CONF_RSSI_THRESHOLD: Final = "rssi_threshold"
CONF_UI_MODE: Final = "ui_mode"
CONF_TARGETS: Final = "targets"

# Keys of the YAML configuration of version 1.x, which is imported once.
CONF_YAML_URL: Final = "iptime_url"
CONF_YAML_ID: Final = "iptime_id"
CONF_YAML_PASSWORD: Final = "iptime_pw"
CONF_YAML_MAC: Final = "mac"

UI_MODE_AUTO: Final = "auto"

DEFAULT_HOST: Final = "192.168.0.1"
DEFAULT_USERNAME: Final = "admin"

# The defaults match version 1.x: poll every 5 seconds, count a phone as
# away once it is missing for more than 5 seconds (the second missed poll)
# and ignore stations whose signal is weaker than -81 dBm.

# Seconds between polls of the router.
DEFAULT_SCAN_INTERVAL: Final = 5
MIN_SCAN_INTERVAL: Final = 5
MAX_SCAN_INTERVAL: Final = 300

# Seconds a device may be missing from the router before it counts as away.
DEFAULT_CONSIDER_HOME: Final = 5
MAX_CONSIDER_HOME: Final = 3600

# Weakest signal (dBm) still counted as present; 0 turns the check off.
DEFAULT_RSSI_THRESHOLD: Final = -81

# Failed polls in a row that keep the last known state before the
# trackers become unavailable.
TOLERATED_FAILURES: Final = 3

# Seconds to wait before polling again once failures are no longer tolerated.
RETRY_AFTER_FAILURE: Final = 60
