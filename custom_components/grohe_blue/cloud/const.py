"""The addresses and limits of the Grohe cloud API."""

from __future__ import annotations

from typing import Final

BASE_URL: Final = "https://idp2-apigw.cloud.grohe.com"
API_URL: Final = f"{BASE_URL}/v3/iot"
LOGIN_URL: Final = f"{API_URL}/oidc/login"
REFRESH_URL: Final = f"{API_URL}/oidc/refresh"
DASHBOARD_URL: Final = f"{API_URL}/dashboard"

REQUEST_TIMEOUT: Final = 20.0
"""Seconds one request may take, from connecting to the last byte."""
TOKEN_MARGIN: Final = 60.0
"""An access token is renewed this many seconds before it runs out."""
MAX_RETRY_AFTER: Final = 3600.0
"""The longest wait the cloud can ask for that this client honours, in seconds."""
