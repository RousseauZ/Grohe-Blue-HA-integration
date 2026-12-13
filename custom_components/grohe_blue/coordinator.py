"""Keeps the state of one tap, polled from the Grohe cloud, and sends it commands."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError, ServiceValidationError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .cloud import (
    Appliance,
    ApplianceNotFoundError,
    CloudAuthError,
    CloudConnectionError,
    CloudError,
    CloudRejectedError,
    CloudThrottledError,
    GroheClient,
    WaterType,
)
from .const import (
    CONF_ALLOW_DISPENSE,
    CONF_APPLIANCE_ID,
    CONF_REQUEST_MEASUREMENT,
    CONF_SCAN_INTERVAL,
    DEFAULT_ALLOW_DISPENSE,
    DEFAULT_AMOUNT_ML,
    DEFAULT_REQUEST_MEASUREMENT,
    DEFAULT_SCAN_INTERVAL_MIN,
    DOMAIN,
    LOGGER,
    MANUFACTURER,
    MAX_AMOUNT_ML,
    MIN_AMOUNT_ML,
    MODEL,
)

type GroheBlueConfigEntry = ConfigEntry[GroheBlueCoordinator]

# Seconds the tap gets to report a measurement after it was asked to. The Grohe Smarthome integration waits
# 10 seconds, then reads again. The tests set it to zero.
MEASUREMENT_DELAY = 10.0
# The longest wait that a throttled cloud makes the coordinator add, in seconds.
MAX_BACKOFF = 3600.0


@dataclass(frozen=True, slots=True)
class LastResult:
    """What became of the last dispense command, as the sensor "Last result" shows it."""

    result: str
    at: datetime
    amount_ml: int
    water_type: str
    status_code: int | None = None


class GroheBlueCoordinator(DataUpdateCoordinator[Appliance]):
    """Polls the dashboard of the account for one tap, and sends the commands of the entities and actions.

    The cloud rations its requests, so the coordinator is gentle with it: it polls every quarter of an hour by
    default, and when the cloud holds a request back it keeps the last values and waits longer each time.
    """

    config_entry: GroheBlueConfigEntry

    def __init__(self, hass: HomeAssistant, entry: GroheBlueConfigEntry, client: GroheClient) -> None:
        """Prepare the coordinator; nothing is sent before the first refresh."""
        self.interval = timedelta(minutes=int(entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL_MIN)))
        super().__init__(
            hass, LOGGER, config_entry=entry, name=f"{DOMAIN} {entry.title}", update_interval=self.interval
        )
        self.client = client
        self.appliance_id: str = entry.data[CONF_APPLIANCE_ID]
        self.request_measurement: bool = bool(entry.options.get(CONF_REQUEST_MEASUREMENT, DEFAULT_REQUEST_MEASUREMENT))
        self.amount_ml: int = DEFAULT_AMOUNT_ML
        self.last_result: LastResult | None = None
        self.throttled_updates = 0  # the updates in a row that the cloud held back

    @property
    def allow_dispense(self) -> bool:
        """Say whether pouring from Home Assistant is allowed.

        The option is read every time, not once at the setup, so that a change counts the moment it is saved: also for
        a pour of this coordinator that is still waiting for its turn when the entry is reloaded.
        """
        return bool(self.config_entry.options.get(CONF_ALLOW_DISPENSE, DEFAULT_ALLOW_DISPENSE))

    @property
    def device_info(self) -> DeviceInfo:
        """Return the device all entities belong to."""
        appliance = self.data
        return DeviceInfo(
            identifiers={(DOMAIN, self.appliance_id)},
            manufacturer=MANUFACTURER,
            model=MODEL,
            name=self.config_entry.title,
            serial_number=appliance.serial_number if appliance else None,
            sw_version=appliance.firmware if appliance else None,
        )

    async def _async_update_data(self) -> Appliance:
        """Read the tap's state from the dashboard, after asking it for a fresh measurement if the option says so.

        A cloud that holds the request back is not an error to show: the last values stay, and the next
        update comes later. A login that no longer works starts the reauthentication.
        """
        try:
            if self.data is not None and self.request_measurement:
                await self._async_request_measurement(self.data)
            appliance = await self.client.async_appliance(self.appliance_id)
        except CloudAuthError as err:
            raise ConfigEntryAuthFailed(translation_domain=DOMAIN, translation_key="login_required") from err
        except CloudThrottledError as err:
            return self._async_hold_back(err)
        except ApplianceNotFoundError as err:
            raise UpdateFailed(translation_domain=DOMAIN, translation_key="appliance_missing") from err
        except CloudError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="cloud_unreachable",
                translation_placeholders={"error": str(err)},
            ) from err
        if self.throttled_updates:
            LOGGER.info("%s: the Grohe cloud answers again", self.config_entry.title)
            self.throttled_updates = 0
            self.update_interval = self.interval
        return appliance

    async def _async_request_measurement(self, appliance: Appliance) -> None:
        """Ask the tap to measure, and give it a moment to report.

        The request is a courtesy, so most failures are not an error: the dashboard is read all the same. A login that
        ended and a cloud that holds requests back are passed on: asking the cloud for more would not help.
        """
        try:
            await self.client.async_request_measurement(appliance)
        except (CloudAuthError, CloudThrottledError):
            raise
        except CloudError as err:
            LOGGER.debug("%s: the request for a measurement failed: %s", self.config_entry.title, err)
            return
        await asyncio.sleep(MEASUREMENT_DELAY)

    def _async_hold_back(self, err: CloudThrottledError) -> Appliance:
        """Keep the last values, wait longer, and say so once. Without last values the setup is retried later."""
        self.throttled_updates += 1
        seconds = self.interval.total_seconds()
        wait = max(seconds, err.retry_after or 0.0, min(seconds * 2**self.throttled_updates, MAX_BACKOFF))
        self.update_interval = timedelta(seconds=wait)
        if self.throttled_updates == 1:
            LOGGER.warning(
                "%s: the Grohe cloud holds back the requests; keeping the last values and trying again in %d minutes",
                self.config_entry.title,
                round(wait / 60),
            )
        if self.data is None:
            raise UpdateFailed(translation_domain=DOMAIN, translation_key="cloud_throttled", retry_after=wait) from err
        return self.data

    async def async_dispense(self, amount_ml: int, water_type: WaterType) -> None:
        """Pour, or raise an error that says why the cloud did not take the command."""
        self._check_dispensing_allowed()
        if not MIN_AMOUNT_ML <= amount_ml <= MAX_AMOUNT_ML:
            raise self._error(
                "amount_out_of_range",
                ServiceValidationError,
                amount=str(amount_ml),
                min=str(MIN_AMOUNT_ML),
                max=str(MAX_AMOUNT_ML),
            )
        name = water_type.name.lower()
        appliance = self.data
        if appliance.online is False:
            # A command for a tap that is off the internet might be kept by the cloud and carried out later,
            # when nobody expects water: do not send it.
            self._record("offline", amount_ml, name)
            raise self._error("offline")
        LOGGER.info("%s: dispensing %d ml %s", self.config_entry.title, amount_ml, name)
        try:
            # The pour may have to wait for a command that is on its way. The check is made again when its turn comes,
            # because the option may have been switched off in the meantime.
            status = await self.client.async_dispense(
                appliance, amount_ml, water_type, precondition=self._check_dispensing_allowed
            )
        except CloudAuthError as err:
            self._record("login_required", amount_ml, name)
            self.config_entry.async_start_reauth(self.hass)
            raise self._error("login_required") from err
        except CloudThrottledError as err:
            self._record("throttled", amount_ml, name)
            raise self._error("throttled") from err
        except CloudConnectionError as err:
            self._record("unreachable", amount_ml, name)
            raise self._error("unreachable") from err
        except CloudRejectedError as err:
            self._record("rejected", amount_ml, name, err.status)
            raise self._error("rejected", status=str(err.status)) from err
        except CloudError as err:
            self._record("rejected", amount_ml, name)
            raise self._error("cloud_error") from err
        self._record("accepted", amount_ml, name, status)

    def _check_dispensing_allowed(self) -> None:
        """Raise unless pouring is allowed: the last line of defence of the option.

        Whatever asks, no pour command leaves Home Assistant, and nothing is recorded, since no command was made.
        """
        if not self.allow_dispense:
            raise self._error("dispensing_disabled", ServiceValidationError)

    def _record(self, result: str, amount_ml: int, water_type: str, status_code: int | None = None) -> None:
        self.last_result = LastResult(result, dt_util.utcnow(), amount_ml, water_type, status_code)
        self.async_update_listeners()

    def _error(
        self, key: str, kind: type[HomeAssistantError] = HomeAssistantError, **placeholders: str
    ) -> HomeAssistantError:
        """Return an error whose translated message names the tap."""
        return kind(
            translation_domain=DOMAIN,
            translation_key=key,
            translation_placeholders={"name": self.config_entry.title, **placeholders},
        )
