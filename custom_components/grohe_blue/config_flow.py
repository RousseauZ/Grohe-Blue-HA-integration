"""Set up a tap by logging in to the Grohe cloud, and log in again when the cloud asks for it."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import aiohttp
import probatio
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult, OptionsFlowWithReload
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_create_clientsession, async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .cloud import (
    APPLIANCE_TYPE_BLUE_HOME,
    Appliance,
    CloudAuthError,
    CloudConnectionError,
    CloudError,
    CloudThrottledError,
    GroheClient,
    Tokens,
    async_login,
)
from .const import (
    CONF_ALLOW_DISPENSE,
    CONF_APPLIANCE_ID,
    CONF_REFRESH_TOKEN,
    CONF_REQUEST_MEASUREMENT,
    CONF_SCAN_INTERVAL,
    DEFAULT_ALLOW_DISPENSE,
    DEFAULT_REQUEST_MEASUREMENT,
    DEFAULT_SCAN_INTERVAL_MIN,
    DOMAIN,
    LOGGER,
    MAX_SCAN_INTERVAL_MIN,
    MIN_SCAN_INTERVAL_MIN,
)
from .coordinator import GroheBlueConfigEntry

LOGIN_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_EMAIL): TextSelector(
            TextSelectorConfig(type=TextSelectorType.EMAIL, autocomplete="username")
        ),
        probatio.Required(CONF_PASSWORD): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="current-password")
        ),
    }
)
OPTIONS_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_ALLOW_DISPENSE, default=DEFAULT_ALLOW_DISPENSE): BooleanSelector(),
        probatio.Required(CONF_SCAN_INTERVAL, default=DEFAULT_SCAN_INTERVAL_MIN): NumberSelector(
            NumberSelectorConfig(
                min=MIN_SCAN_INTERVAL_MIN,
                max=MAX_SCAN_INTERVAL_MIN,
                step=1,
                unit_of_measurement="min",
                mode=NumberSelectorMode.BOX,
            )
        ),
        probatio.Required(CONF_REQUEST_MEASUREMENT, default=DEFAULT_REQUEST_MEASUREMENT): BooleanSelector(),
    }
)
CONF_APPLIANCE = "appliance"


@dataclass(frozen=True, slots=True)
class Login:
    """What a login gives: the tokens, and the appliances of the account."""

    tokens: Tokens
    appliances: list[Appliance]


def login_error(err: CloudError) -> str:
    """Return the key of the form error for something that went wrong during a login."""
    if isinstance(err, CloudAuthError):
        return "invalid_auth"
    if isinstance(err, CloudThrottledError):
        return "cloud_throttled"
    if isinstance(err, CloudConnectionError):
        return "cloud_unreachable"
    return "cloud_unexpected"


class GroheBlueConfigFlow(ConfigFlow, domain=DOMAIN):
    """Config flow: a login, then the choice of the tap when the account has more than one."""

    VERSION = 2

    def __init__(self) -> None:
        """Start without a login."""
        self._email = ""
        self._tokens: Tokens | None = None
        self._appliances: list[Appliance] = []

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: GroheBlueConfigEntry) -> GroheBlueOptionsFlow:
        """Return the flow of the options."""
        return GroheBlueOptionsFlow()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Log in to the Grohe cloud. The password is used for this login only: it is not stored."""
        errors: dict[str, str] = {}
        if user_input is not None:
            email = user_input[CONF_EMAIL].strip()
            login, error = await self._async_log_in(email, user_input[CONF_PASSWORD])
            if login is not None:
                self._email, self._tokens = email, login.tokens
                self._appliances = [item for item in login.appliances if item.type == APPLIANCE_TYPE_BLUE_HOME]
                if self._appliances:
                    return await self.async_step_appliance()
                error = "no_appliances"
            errors["base"] = error or "cloud_unexpected"
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                LOGIN_SCHEMA, {CONF_EMAIL: user_input[CONF_EMAIL]} if user_input else None
            ),
            errors=errors,
        )

    async def async_step_appliance(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Choose the tap when the account has more than one that is not set up yet."""
        assert self._tokens is not None
        current = self._async_current_ids(include_ignore=False)
        choices = [item for item in self._appliances if item.appliance_id not in current]
        if not choices:
            return self.async_abort(reason="already_configured")
        if user_input is None and len(choices) > 1:
            options = [SelectOptionDict(value=item.appliance_id, label=_label(item)) for item in choices]
            return self.async_show_form(
                step_id="appliance",
                data_schema=probatio.Schema(
                    {
                        probatio.Required(CONF_APPLIANCE): SelectSelector(
                            SelectSelectorConfig(options=options, mode=SelectSelectorMode.LIST)
                        )
                    }
                ),
            )
        chosen = choices[0]
        if user_input is not None:
            chosen = next(item for item in choices if item.appliance_id == user_input[CONF_APPLIANCE])
        await self.async_set_unique_id(chosen.appliance_id, raise_on_progress=False)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title=chosen.name,
            data={
                CONF_EMAIL: self._email,
                CONF_REFRESH_TOKEN: self._tokens.refresh_token,
                CONF_APPLIANCE_ID: chosen.appliance_id,
            },
        )

    async def async_step_reauth(self, entry_data: dict[str, Any]) -> ConfigFlowResult:
        """The cloud no longer accepts the login: ask for it again."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Log in again, with the account the tap belongs to."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            email = user_input[CONF_EMAIL].strip()
            login, error = await self._async_log_in(email, user_input[CONF_PASSWORD])
            if login is not None:
                if all(item.appliance_id != entry.data.get(CONF_APPLIANCE_ID) for item in login.appliances):
                    return self.async_abort(reason="wrong_account")
                # A reason of its own: without one, Home Assistant shows its general text instead of this integration's.
                return self.async_update_reload_and_abort(
                    entry,
                    data_updates={CONF_EMAIL: email, CONF_REFRESH_TOKEN: login.tokens.refresh_token},
                    reason="reauth_successful",
                )
            errors["base"] = error or "cloud_unexpected"
        email = (user_input or entry.data).get(CONF_EMAIL)
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=self.add_suggested_values_to_schema(LOGIN_SCHEMA, {CONF_EMAIL: email} if email else None),
            errors=errors,
            description_placeholders={"name": entry.title},
        )

    async def _async_log_in(self, email: str, password: str) -> tuple[Login | None, str | None]:
        """Log in and list the appliances; return the login, or the key of the error to show."""
        # A session of its own: the login form needs its cookies, and they go when the session does.
        session = async_create_clientsession(self.hass, auto_cleanup=False, cookie_jar=aiohttp.CookieJar())
        try:
            tokens = await async_login(session, email, password)
        except CloudError as err:
            LOGGER.log(10 if isinstance(err, CloudAuthError) else 30, "The Grohe login failed: %s", err)
            return None, login_error(err)
        finally:
            session.detach()
        try:
            appliances = await GroheClient(async_get_clientsession(self.hass), tokens).async_dashboard()
        except CloudError as err:
            LOGGER.warning("The Grohe dashboard could not be read after the login: %s", err)
            return None, login_error(err)
        return Login(tokens, appliances), None


def _label(appliance: Appliance) -> str:
    return f"{appliance.name} ({appliance.serial_number})" if appliance.serial_number else appliance.name


class GroheBlueOptionsFlow(OptionsFlowWithReload):
    """The options: whether Home Assistant may pour, how often to poll, and whether to ask the tap for a measurement.

    A change reloads the entry.
    """

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Change the options."""
        if user_input is not None:
            return self.async_create_entry(
                data={
                    CONF_ALLOW_DISPENSE: bool(user_input[CONF_ALLOW_DISPENSE]),
                    CONF_SCAN_INTERVAL: int(user_input[CONF_SCAN_INTERVAL]),
                    CONF_REQUEST_MEASUREMENT: bool(user_input[CONF_REQUEST_MEASUREMENT]),
                }
            )
        return self.async_show_form(
            step_id="init", data_schema=self.add_suggested_values_to_schema(OPTIONS_SCHEMA, self.config_entry.options)
        )
