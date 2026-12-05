"""A client of the Grohe cloud. It imports nothing from Home Assistant."""

from __future__ import annotations

from .client import GroheClient
from .const import API_URL, BASE_URL, DASHBOARD_URL, LOGIN_URL, REFRESH_URL
from .errors import (
    ApplianceNotFoundError,
    CloudAuthError,
    CloudConnectionError,
    CloudError,
    CloudRejectedError,
    CloudResponseError,
    CloudThrottledError,
)
from .login import async_login
from .models import APPLIANCE_TYPE_BLUE_HOME, Appliance, Tokens, WaterType, parse_dashboard

__all__ = [
    "API_URL",
    "APPLIANCE_TYPE_BLUE_HOME",
    "BASE_URL",
    "DASHBOARD_URL",
    "LOGIN_URL",
    "REFRESH_URL",
    "Appliance",
    "ApplianceNotFoundError",
    "CloudAuthError",
    "CloudConnectionError",
    "CloudError",
    "CloudRejectedError",
    "CloudResponseError",
    "CloudThrottledError",
    "GroheClient",
    "Tokens",
    "WaterType",
    "async_login",
    "parse_dashboard",
]
