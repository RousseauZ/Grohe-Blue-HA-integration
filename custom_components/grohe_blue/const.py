"""Constants for the Grohe Blue integration."""

from __future__ import annotations

import logging
from typing import Final

from .bluelink import WaterType

DOMAIN: Final = "grohe_blue"
LOGGER = logging.getLogger(__package__)

MANUFACTURER: Final = "Grohe"
MODEL: Final = "Blue Home"

CONF_USER_ID: Final = "user_id"
CONF_PRESHARED_KEY: Final = "preshared_key"
CONF_APPLIANCE_ID: Final = "appliance_id"

# What a new tap pours until the amount is changed: the dial's starting amount (dial_state.hpp).
DEFAULT_AMOUNT_ML: Final = 500
# The amount entity and the action move in steps of this many millilitres, as the dial's own action does.
AMOUNT_STEP_ML: Final = 10

WATER_TYPES: Final = {
    "still": WaterType.STILL,
    "medium": WaterType.MEDIUM,
    "sparkling": WaterType.SPARKLING,
}

# The states of the sensor "Last result": the response codes of the appliance,
# and what can go wrong before the appliance answers at all.
RESULT_OPTIONS: Final = [
    "success",
    "invalid_hmac",
    "timestamp_expired",
    "guest_mode_disabled",
    "appliance_internal_error",
    "unknown_code",
    "not_found",
    "connect_failed",
    "connection_lost",
    "no_response",
]

SERVICE_DISPENSE: Final = "dispense"
SERVICE_STOP: Final = "stop"
ATTR_DEVICE_ID: Final = "device_id"
ATTR_AMOUNT: Final = "amount_ml"
ATTR_WATER_TYPE: Final = "water_type"
