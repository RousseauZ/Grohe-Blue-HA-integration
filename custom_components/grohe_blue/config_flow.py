"""Set up a tap: find it over Bluetooth, fetch its key from the Grohe cloud once, and check the key on the tap."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import aiohttp
import probatio
from homeassistant.components import bluetooth
from homeassistant.config_entries import SOURCE_REAUTH, SOURCE_RECONFIGURE, ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_ADDRESS, CONF_EMAIL, CONF_PASSWORD
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .bluelink import (
    SERVICE_UUID,
    BluelinkError,
    ConnectError,
    Credentials,
    CredentialsError,
    DeviceNotFoundError,
    ResponseCode,
)
from .cloud import (
    Appliance,
    CloudAuthError,
    CloudConnectionError,
    CloudCredentials,
    CloudError,
    async_fetch_credentials,
)
from .const import CONF_APPLIANCE_ID, CONF_PRESHARED_KEY, CONF_USER_ID, DOMAIN, LOGGER
from .coordinator import make_session

CLOUD_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_EMAIL): TextSelector(
            TextSelectorConfig(type=TextSelectorType.EMAIL, autocomplete="username")
        ),
        probatio.Required(CONF_PASSWORD): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="current-password")
        ),
    }
)
CONF_APPLIANCE = "appliance"


def is_grohe_blue(info: bluetooth.BluetoothServiceInfoBleak) -> bool:
    """Return True for an advertisement of a Grohe Blue Home (its own service UUID)."""
    return SERVICE_UUID in (uuid.lower() for uuid in info.service_uuids)


def tap_name(info: bluetooth.BluetoothServiceInfoBleak) -> str:
    """Return the name a tap advertises, or "Grohe Blue".

    The reference saw the tap advertise no name at all (ARCHITECTURE.md); Home
    Assistant then gives its address as the name.
    """
    name = info.name
    if not name or name.replace("-", ":").upper() == info.address.upper():
        return "Grohe Blue"
    return name


async def async_check_key(hass: Any, address: str, name: str, credentials: Credentials) -> str | None:
    """Send a stop command signed with the key, as grohe_blue_dial's identity probe does; return an error key or None.

    A stop is harmless when nothing pours. As in the reference, any answer but
    INVALID_HMAC means that the tap knows the key: a refusal for another reason,
    such as the time, comes after the key was accepted.
    """
    session = make_session(hass, address, name, credentials)
    try:
        response = await session.stop()
    except DeviceNotFoundError:
        return "not_found"
    except ConnectError:
        return "cannot_connect"
    except CredentialsError as err:
        # Nothing was sent: the key or user id cannot sign a command at all.
        LOGGER.warning("The Grohe cloud returned credentials for %s that cannot be used: %s", name, err)
        return "unusable_key"
    except BluelinkError as err:
        LOGGER.debug("Checking the key of %s failed: %s", name, err)
        return "no_response"
    finally:
        await session.close()
    if response.code == ResponseCode.INVALID_HMAC:
        return "invalid_key"
    if not response.success:
        LOGGER.warning("The key of %s works, but the tap answered the check with %s", name, response.name)
    return None


class GroheBlueConfigFlow(ConfigFlow, domain=DOMAIN):
    """Config flow: Bluetooth discovery or a choice, then a one-time Grohe login."""

    VERSION = 1

    def __init__(self) -> None:
        """Start with nothing found."""
        self._address: str | None = None
        self._name: str = "Grohe Blue"
        self._found: dict[str, str] = {}
        self._user_id: str | None = None
        self._appliances: list[Appliance] = []

    async def async_step_bluetooth(self, discovery_info: bluetooth.BluetoothServiceInfoBleak) -> ConfigFlowResult:
        """A Bluetooth adapter or proxy sees a tap."""
        await self.async_set_unique_id(discovery_info.address)
        self._abort_if_unique_id_configured()
        if not is_grohe_blue(discovery_info):
            return self.async_abort(reason="not_supported")
        self._address = discovery_info.address
        self._name = tap_name(discovery_info)
        self.context["title_placeholders"] = {"name": self._name}
        return await self.async_step_bluetooth_confirm()

    async def async_step_bluetooth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask whether to add the tap that was found."""
        if user_input is not None:
            return await self.async_step_cloud()
        return self.async_show_form(step_id="bluetooth_confirm", description_placeholders={"name": self._name})

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Offer the taps that an adapter or proxy sees and that are not set up yet."""
        if user_input is not None:
            address = user_input[CONF_ADDRESS]
            await self.async_set_unique_id(address, raise_on_progress=False)
            self._abort_if_unique_id_configured()
            self._address = address
            self._name = self._found.get(address, "Grohe Blue")
            return await self.async_step_cloud()

        current = self._async_current_ids(include_ignore=False)
        self._found = {
            info.address: tap_name(info)
            for info in bluetooth.async_discovered_service_info(self.hass, connectable=True)
            if is_grohe_blue(info) and info.address not in current
        }
        if not self._found:
            return self.async_abort(reason="no_devices_found")
        options = [
            SelectOptionDict(value=address, label=f"{name} ({address})")
            for address, name in sorted(self._found.items())
        ]
        return self.async_show_form(
            step_id="user",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_ADDRESS): SelectSelector(
                        SelectSelectorConfig(options=options, mode=SelectSelectorMode.LIST)
                    )
                }
            ),
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """The tap refused the stored key: it was probably paired again in the Grohe app."""
        self._name = self._get_reauth_entry().title
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Explain why the key is fetched again, then log in."""
        if user_input is not None:
            return await self.async_step_cloud()
        return self.async_show_form(step_id="reauth_confirm")

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Fetch the key again on request, for instance after pairing the tap again in the Grohe app."""
        self._name = self._get_reconfigure_entry().title
        return await self.async_step_cloud()

    async def async_step_cloud(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Log in to the Grohe cloud, once, to fetch the user id and the key. The password is not stored."""
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                fetched = await self._async_fetch(user_input[CONF_EMAIL].strip(), user_input[CONF_PASSWORD])
            except CloudAuthError as err:
                LOGGER.debug("The Grohe login failed: %s", err)
                errors["base"] = "invalid_auth"
            except CloudConnectionError as err:
                LOGGER.warning("The Grohe cloud could not be reached: %s", err)
                errors["base"] = "cloud_unreachable"
            except CloudError as err:
                LOGGER.warning("The Grohe cloud answered something unexpected: %s", err)
                errors["base"] = "cloud_unexpected"
            else:
                if not fetched.appliances:
                    errors["base"] = "no_appliances"
                else:
                    self._user_id = fetched.user_id
                    self._appliances = fetched.appliances
                    return await self.async_step_appliance()
        return self.async_show_form(
            step_id="cloud",
            data_schema=self.add_suggested_values_to_schema(
                CLOUD_SCHEMA, {CONF_EMAIL: user_input[CONF_EMAIL]} if user_input else None
            ),
            errors=errors,
            description_placeholders={"name": self._name},
        )

    async def _async_fetch(self, email: str, password: str) -> CloudCredentials:
        # A session of its own: the login form needs its cookies, and they go when the session does.
        session = async_create_clientsession(self.hass, auto_cleanup=False, cookie_jar=aiohttp.CookieJar())
        try:
            return await async_fetch_credentials(session, email, password)
        finally:
            session.detach()

    async def async_step_appliance(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Choose the appliance when the account has more than one, then check its key on the tap."""
        errors: dict[str, str] = {}
        chosen: Appliance | None = None
        if len(self._appliances) == 1 and user_input is None:
            chosen = self._appliances[0]
        elif user_input is not None:
            chosen = self._appliances[int(user_input[CONF_APPLIANCE])]
        if chosen is not None:
            error = await self._async_check(chosen)
            if error is None:
                return self._async_finish(chosen)
            errors["base"] = error
        options = [
            SelectOptionDict(value=str(index), label=appliance.name) for index, appliance in enumerate(self._appliances)
        ]
        return self.async_show_form(
            step_id="appliance",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_APPLIANCE, default="0"): SelectSelector(
                        SelectSelectorConfig(options=options, mode=SelectSelectorMode.LIST)
                    )
                }
            ),
            errors=errors,
            description_placeholders={"name": self._name},
        )

    async def _async_check(self, appliance: Appliance) -> str | None:
        assert self._user_id is not None
        if self.source in (SOURCE_REAUTH, SOURCE_RECONFIGURE):
            entry = self._get_reauth_entry() if self.source == SOURCE_REAUTH else self._get_reconfigure_entry()
            address = entry.data[CONF_ADDRESS]
            # The tap takes one connection: let go of the integration's own before checking.
            coordinator = getattr(entry, "runtime_data", None)
            if coordinator is not None:
                await coordinator.session.release()
        else:
            assert self._address is not None
            address = self._address
        return await async_check_key(
            self.hass, address, self._name, Credentials(self._user_id, appliance.preshared_key)
        )

    def _async_finish(self, appliance: Appliance) -> ConfigFlowResult:
        assert self._user_id is not None
        data = {
            CONF_USER_ID: self._user_id,
            CONF_PRESHARED_KEY: appliance.preshared_key,
            CONF_APPLIANCE_ID: appliance.appliance_id,
        }
        if self.source == SOURCE_REAUTH:
            # A reason of its own: without one, Home Assistant shows its general text instead of this integration's.
            return self.async_update_reload_and_abort(
                self._get_reauth_entry(), data_updates=data, reason="reauth_successful"
            )
        if self.source == SOURCE_RECONFIGURE:
            return self.async_update_reload_and_abort(
                self._get_reconfigure_entry(), data_updates=data, reason="key_refetched"
            )
        assert self._address is not None
        return self.async_create_entry(title=appliance.name, data={CONF_ADDRESS: self._address, **data})
