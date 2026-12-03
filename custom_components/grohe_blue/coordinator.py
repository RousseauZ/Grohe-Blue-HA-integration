"""Connects one bluelink session to Home Assistant."""

from __future__ import annotations

from collections.abc import Awaitable
from dataclasses import dataclass
from datetime import datetime

from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH, DeviceInfo
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .bluelink import (
    MAX_AMOUNT_ML,
    MIN_AMOUNT_ML,
    BusyError,
    ConnectError,
    ConnectionLostError,
    Credentials,
    CredentialsError,
    DeviceNotFoundError,
    NoResponseError,
    Response,
    ResponseCode,
    Session,
    SessionOptions,
    StillPouringError,
    WaterType,
)
from .bluelink.session import Connector, bleak_connect
from .const import CONF_PRESHARED_KEY, CONF_USER_ID, DEFAULT_AMOUNT_ML, DOMAIN, LOGGER, MANUFACTURER, MODEL

type GroheBlueConfigEntry = ConfigEntry[GroheBlueCoordinator]

# The timings of the session and how it connects; the tests replace them.
SESSION_OPTIONS = SessionOptions()
CONNECT: Connector = bleak_connect


@dataclass(frozen=True, slots=True)
class LastResult:
    """The outcome of the last command, as the sensor "Last result" shows it."""

    result: str
    command: str
    at: datetime
    amount_ml: int | None = None
    water_type: str | None = None
    code: int | None = None
    appliance_timestamp: int | None = None


def result_name(response: Response) -> str:
    """Return the sensor state for a response; one with a code nobody has seen is ``unknown_code``."""
    try:
        return ResponseCode(response.code).name.lower()
    except ValueError:
        return "unknown_code"


def make_session(hass: HomeAssistant, address: str, name: str, credentials: Credentials) -> Session:
    """Return a session that finds the appliance through every adapter and proxy Home Assistant has."""
    return Session(
        name,
        lambda: bluetooth.async_ble_device_from_address(hass, address, connectable=True),
        credentials,
        connect=CONNECT,
        options=SESSION_OPTIONS,
    )


class GroheBlueCoordinator(DataUpdateCoordinator[LastResult | None]):
    """Sends the commands of the entities and actions, and keeps the last outcome.

    Nothing is polled: the tap reports nothing by itself. The data is the
    outcome of the last command, and the coordinator follows whether a
    Bluetooth adapter or proxy can see the tap.
    """

    config_entry: GroheBlueConfigEntry

    def __init__(self, hass: HomeAssistant, entry: GroheBlueConfigEntry) -> None:
        """Prepare the coordinator; nothing is sent before the first command."""
        super().__init__(hass, LOGGER, config_entry=entry, name=f"{DOMAIN} {entry.title}", update_interval=None)
        self.address: str = entry.data[CONF_ADDRESS]
        self.session = make_session(
            hass,
            self.address,
            entry.title,
            Credentials(entry.data[CONF_USER_ID], entry.data[CONF_PRESHARED_KEY]),
        )
        self.session.on_change = self.async_update_listeners
        self.amount_ml: int = DEFAULT_AMOUNT_ML
        self.present = bluetooth.async_address_present(hass, self.address, connectable=True)
        self.data = None

    @property
    def device_info(self) -> DeviceInfo:
        """Return the device all entities belong to."""
        return DeviceInfo(
            identifiers={(DOMAIN, self.address)},
            connections={(CONNECTION_BLUETOOTH, self.address)},
            manufacturer=MANUFACTURER,
            model=MODEL,
            name=self.config_entry.title,
        )

    @property
    def available(self) -> bool:
        """Return True while the tap can be reached.

        A device that is connected often stops advertising, so a connection
        counts as reachable too: the stop button must work during a pour.
        """
        return self.present or self.session.connected

    async def _async_update_data(self) -> LastResult | None:
        """Answer a request to refresh, such as homeassistant.update_entity, with what is known.

        Nothing is asked of the tap: it reports nothing by itself, and a command
        would hold its only connection.
        """
        return self.data

    @callback
    def async_start(self) -> None:
        """Follow whether an adapter or proxy sees the tap."""
        self.config_entry.async_on_unload(
            bluetooth.async_register_callback(
                self.hass,
                self._async_seen,
                bluetooth.BluetoothCallbackMatcher(address=self.address, connectable=True),
                bluetooth.BluetoothScanningMode.PASSIVE,
            )
        )
        self.config_entry.async_on_unload(
            bluetooth.async_track_unavailable(self.hass, self._async_gone, self.address, connectable=True)
        )

    @callback
    def _async_seen(self, _info: bluetooth.BluetoothServiceInfoBleak, _change: bluetooth.BluetoothChange) -> None:
        if not self.present:
            self.present = True
            self.async_update_listeners()

    @callback
    def _async_gone(self, _info: bluetooth.BluetoothServiceInfoBleak) -> None:
        if self.present:
            self.present = False
            self.async_update_listeners()

    async def async_dispense(self, amount_ml: int, water_type: WaterType) -> None:
        """Pour, or raise an error that says why the tap did not."""
        if not MIN_AMOUNT_ML <= amount_ml <= MAX_AMOUNT_ML:
            raise self._error(
                "amount_out_of_range",
                ServiceValidationError,
                amount=str(amount_ml),
                min=str(MIN_AMOUNT_ML),
                max=str(MAX_AMOUNT_ML),
            )
        name = water_type.name.lower()
        LOGGER.info("%s: dispensing %d ml %s", self.config_entry.title, amount_ml, name)
        await self._async_run(
            "dispense", self.session.dispense(amount_ml, water_type), amount_ml=amount_ml, water_type=name
        )

    async def async_stop(self) -> None:
        """Stop pouring, or raise an error that says why the tap did not answer."""
        LOGGER.info("%s: stop", self.config_entry.title)
        await self._async_run("stop", self.session.stop())

    async def _async_run(
        self, command: str, call: Awaitable[Response], *, amount_ml: int | None = None, water_type: str | None = None
    ) -> None:
        def record(result: str, response: Response | None = None) -> None:
            self.async_set_updated_data(
                LastResult(
                    result=result,
                    command=command,
                    at=dt_util.utcnow(),
                    amount_ml=amount_ml,
                    water_type=water_type,
                    code=None if response is None else response.code,
                    appliance_timestamp=None if response is None else response.timestamp,
                )
            )

        try:
            response: Response = await call
        except StillPouringError as err:  # refused before anything was sent: not a result of the tap
            raise self._error("still_pouring") from err
        except BusyError as err:
            raise self._error("busy") from err
        except DeviceNotFoundError as err:
            record("not_found")
            raise self._error("not_found") from err
        except ConnectError as err:
            record("connect_failed")
            raise self._error("connect_failed") from err
        except ConnectionLostError as err:
            record("connection_lost")
            raise self._error("connection_lost") from err
        except NoResponseError as err:
            record("no_response")
            raise self._error("no_response") from err
        except CredentialsError as err:
            record("invalid_hmac")
            self.config_entry.async_start_reauth(self.hass)
            raise self._error("invalid_hmac") from err

        result = result_name(response)
        record(result, response)
        if response.success:
            return
        LOGGER.warning("%s: the tap refused the %s command: %s", self.config_entry.title, command, result)
        if response.code == ResponseCode.INVALID_HMAC:
            # The key no longer fits, most likely because the tap was paired again in the Grohe app.
            self.config_entry.async_start_reauth(self.hass)
        if result == "unknown_code":
            raise self._error("unknown_code", code=str(response.code))
        raise self._error(result)  # the name of a known response code, such as "guest_mode_disabled"

    def _error(
        self, key: str, kind: type[HomeAssistantError] = HomeAssistantError, **placeholders: str
    ) -> HomeAssistantError:
        """Return an error whose translated message names the tap."""
        return kind(
            translation_domain=DOMAIN,
            translation_key=key,
            translation_placeholders={"name": self.config_entry.title, **placeholders},
        )

    async def async_shutdown(self) -> None:
        """Release the tap's connection."""
        await super().async_shutdown()
        await self.session.close()
