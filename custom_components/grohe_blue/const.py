"""Constants for the Grohe Blue integration."""

from __future__ import annotations

import logging
from typing import Final

from .cloud import WaterType

DOMAIN: Final = "grohe_blue"
LOGGER = logging.getLogger(__package__)

MANUFACTURER: Final = "Grohe"
MODEL: Final = "Blue Home"

# What a config entry holds: the Grohe login's refresh token (the cloud replaces it at every refresh, so it is
# stored again each time), and which appliance of the account the entry is for. The password is never stored.
CONF_REFRESH_TOKEN: Final = "refresh_token"
CONF_APPLIANCE_ID: Final = "appliance_id"

# The options. With dispensing off and no request for a measurement, Home Assistant sends the tap no command at
# all: it logs in, renews the login and reads the dashboard.
CONF_ALLOW_DISPENSE: Final = "allow_dispense"
CONF_SCAN_INTERVAL: Final = "scan_interval"
CONF_REQUEST_MEASUREMENT: Final = "request_measurement"
DEFAULT_ALLOW_DISPENSE: Final = True
DEFAULT_REQUEST_MEASUREMENT: Final = False
DEFAULT_SCAN_INTERVAL_MIN: Final = 15
MIN_SCAN_INTERVAL_MIN: Final = 1
MAX_SCAN_INTERVAL_MIN: Final = 120

# The entities that exist only while dispensing is allowed. Their unique ids are the appliance id and one of these.
DISPENSING_ENTITY_KEYS: Final = frozenset(
    {"dispense_still", "dispense_medium", "dispense_sparkling", "amount", "last_result"}
)

# The amount the buttons pour until it is changed, and what the amount and the action accept. The range is
# the one of the Bluetooth dial that this project started from; the cloud's own limits are not documented.
DEFAULT_AMOUNT_ML: Final = 500
MIN_AMOUNT_ML: Final = 100
MAX_AMOUNT_ML: Final = 2000
AMOUNT_STEP_ML: Final = 10

WATER_TYPES: Final = {
    "still": WaterType.STILL,
    "medium": WaterType.MEDIUM,
    "sparkling": WaterType.SPARKLING,
}

# The states of the sensor "Last result": what became of the last dispense command. "accepted" means that the
# cloud took the command. It does not mean that the tap poured: the cloud does not say.
RESULT_OPTIONS: Final = ["accepted", "offline", "rejected", "throttled", "unreachable", "login_required"]

SERVICE_DISPENSE: Final = "dispense"
ATTR_DEVICE_ID: Final = "device_id"
ATTR_AMOUNT: Final = "amount_ml"
ATTR_WATER_TYPE: Final = "water_type"
