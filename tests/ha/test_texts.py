"""The texts: every message reaches the owner through a translation key, in English and in Dutch.

A missing text shows as a raw key, a misspelt placeholder as a literal "{name}". Nothing else in the suite
reads translations/*.json, icons.json or services.yaml.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er

import custom_components.grohe_blue as integration
from custom_components.grohe_blue.bluelink import ResponseCode, WaterType
from custom_components.grohe_blue.config_flow import CLOUD_SCHEMA, CONF_APPLIANCE
from custom_components.grohe_blue.const import DOMAIN, RESULT_OPTIONS, WATER_TYPES

PACKAGE = Path(integration.__file__).parent
LANGUAGES = ("en", "nl")
# The errors of the actions themselves come before a tap is chosen, so they name none.
ACTION_ERRORS = {"unknown_device", "choose_device", "no_tap"}
# What an error of a tap says besides the name of the tap.
MORE_PLACEHOLDERS = {"amount_out_of_range": {"amount", "min", "max"}, "unknown_code": {"code"}}


def texts(language: str) -> dict[str, Any]:
    return json.loads((PACKAGE / "translations" / f"{language}.json").read_text(encoding="utf-8"))


def flat(tree: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    """Return the leaves of a translation file under their dotted path."""
    leaves: dict[str, Any] = {}
    for key, value in tree.items():
        if isinstance(value, dict):
            leaves.update(flat(value, f"{prefix}{key}."))
        else:
            leaves[f"{prefix}{key}"] = value
    return leaves


def placeholders(text: str) -> set[str]:
    return set(re.findall(r"\{(\w*)\}", text))


def test_both_languages_have_the_same_texts() -> None:
    english, dutch = flat(texts("en")), flat(texts("nl"))
    assert sorted(english) == sorted(dutch)
    empty = [key for key, text in (english | dutch).items() if not isinstance(text, str) or not text.strip()]
    assert not empty


def test_placeholders_are_the_same_in_both_languages() -> None:
    english, dutch = flat(texts("en")), flat(texts("nl"))
    different = {
        key: (english[key], dutch[key]) for key in english if placeholders(english[key]) != placeholders(dutch[key])
    }
    assert not different


def test_every_error_has_a_text_and_an_error_of_a_tap_names_it() -> None:
    coordinator = (PACKAGE / "coordinator.py").read_text(encoding="utf-8")
    services = (PACKAGE / "services.py").read_text(encoding="utf-8")
    # Read from the source, so that a new error cannot be forgotten; adapt the patterns when the way of raising changes.
    raised = set(re.findall(r'self\._error\(\s*"(\w+)"', coordinator))
    assert raised >= {
        "amount_out_of_range",
        "not_found",
        "connect_failed",
        "connection_lost",
        "no_response",
        "invalid_hmac",
        "unknown_code",
    }
    # A command the tap refuses raises the name of its response code.
    raised |= {code.name.lower() for code in ResponseCode if code is not ResponseCode.SUCCESS}
    actions = set(re.findall(r'"(\w+)"', " ".join(re.findall(r"translation_key=(.+)", services))))
    assert actions == ACTION_ERRORS
    for language in LANGUAGES:
        messages = texts(language)["exceptions"]
        assert set(messages) == raised | ACTION_ERRORS, language
        for key in raised:
            assert placeholders(messages[key]["message"]) == {"name"} | MORE_PLACEHOLDERS.get(key, set()), (
                f"{language}: {key}"
            )
        for key in ACTION_ERRORS:
            assert not placeholders(messages[key]["message"]), f"{language}: {key}"


async def test_an_error_names_the_tap(hass: HomeAssistant, setup, tap) -> None:
    tap.refuse_connect = True
    await setup()
    with pytest.raises(HomeAssistantError) as raised:
        await hass.services.async_call("button", "press", {"entity_id": "button.kitchen_stop"}, blocking=True)
    error = raised.value
    assert error.translation_domain == DOMAIN and error.translation_placeholders == {"name": "Kitchen"}
    # What the log and an automation trace show (always English).
    assert str(error).startswith("Kitchen ") and "{" not in str(error)
    # What the frontend fills in, in the language of the user.
    for language in LANGUAGES:
        message = texts(language)["exceptions"][error.translation_key]["message"]
        assert "Kitchen" in message.format(**error.translation_placeholders)


async def test_an_amount_out_of_range_names_the_tap_and_the_range(hass: HomeAssistant, setup, tap) -> None:
    entry = await setup()
    with pytest.raises(ServiceValidationError) as raised:
        await entry.runtime_data.async_dispense(50, WaterType.STILL)
    assert raised.value.translation_placeholders == {"name": "Kitchen", "amount": "50", "min": "100", "max": "2000"}
    # Home Assistant drops the full stop at the end of an error message.
    assert str(raised.value) == "50 ml is outside what Kitchen pours: 100 to 2000 ml"
    assert tap.received == []


async def test_every_entity_has_a_name_and_every_name_an_entity(hass: HomeAssistant, setup, tap) -> None:
    entry = await setup()
    await hass.services.async_call("button", "press", {"entity_id": "button.kitchen_stop"}, blocking=True)
    registered = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    assert all(found.translation_key for found in registered)
    translated = {(found.domain, found.translation_key) for found in registered}
    shown = set(hass.states.get("sensor.kitchen_last_result").attributes)
    for language in LANGUAGES:
        entities = texts(language)["entity"]
        assert {(domain, key) for domain, keys in entities.items() for key in keys} == translated, language
        for domain, key in translated:
            assert entities[domain][key]["name"].strip(), f"{language}: {domain}.{key}"
        last_result = entities["sensor"]["last_result"]
        assert set(last_result["state"]) == set(RESULT_OPTIONS), language
        assert set(last_result["state_attributes"]) <= shown, language

    icons = json.loads((PACKAGE / "icons.json").read_text(encoding="utf-8"))
    assert {(domain, key) for domain, keys in icons["entity"].items() for key in keys} <= translated
    assert set(icons["entity"]["sensor"]["last_result"]["state"]) <= set(RESULT_OPTIONS)
    wrong = {path: icon for path, icon in flat(icons).items() if not re.fullmatch(r"mdi:[a-z0-9-]+", icon)}
    assert not wrong


async def test_entity_names_in_dutch(hass: HomeAssistant, setup) -> None:
    hass.config.language = "nl"
    await setup()
    names = {found.entity_id: found.name for found in hass.states.async_all()}
    assert names["button.kitchen_plat_water_tappen"] == "Kitchen Plat water tappen"
    assert names["button.kitchen_licht_bruisend_water_tappen"] == "Kitchen Licht bruisend water tappen"
    assert names["button.kitchen_bruisend_water_tappen"] == "Kitchen Bruisend water tappen"
    assert names["button.kitchen_stoppen"] == "Kitchen Stoppen"
    assert names["number.kitchen_hoeveelheid"] == "Kitchen Hoeveelheid"
    assert names["sensor.kitchen_laatste_resultaat"] == "Kitchen Laatste resultaat"
    assert names["binary_sensor.kitchen_verbonden"] == "Kitchen Verbonden"


def test_every_action_and_field_has_a_text_and_an_icon() -> None:
    described = yaml.safe_load((PACKAGE / "services.yaml").read_text(encoding="utf-8"))
    icons = json.loads((PACKAGE / "icons.json").read_text(encoding="utf-8"))["services"]
    assert set(icons) == set(described)
    options = described["dispense"]["fields"]["water_type"]["selector"]["select"]["options"]
    assert set(options) == set(WATER_TYPES)
    for language in LANGUAGES:
        actions = texts(language)["services"]
        assert set(actions) == set(described), language
        for name, action in described.items():
            assert set(actions[name]["fields"]) == set(action["fields"]), f"{language}: {name}"
        assert set(texts(language)["selector"]["water_type"]["options"]) == set(options), language


def test_every_outcome_of_the_forms_has_a_text() -> None:
    source = (PACKAGE / "config_flow.py").read_text(encoding="utf-8")
    # Read from the source, so that a new outcome cannot be forgotten; adapt the patterns when the flow changes.
    errors = set(re.findall(r'errors\["base"\] = "(\w+)"', source))
    errors |= set(re.findall(r'^\s+return "(\w+)"$', source, re.MULTILINE))  # what the check of a key returns
    assert errors >= {
        "invalid_auth",
        "cloud_unreachable",
        "no_appliances",
        "invalid_key",
        "unusable_key",
        "cannot_connect",
    }
    # The flow's own aborts, and the one Home Assistant makes in the integration's name. Its other
    # aborts, such as already_in_progress, show Home Assistant's own texts, whatever the files hold.
    aborts = set(re.findall(r'reason="(\w+)"', source)) | {"already_configured"}
    steps = set(re.findall(r"async def async_step_(\w+)\(", source))
    # These steps show no form of their own: they pass on to the next one.
    forms = steps - {"bluetooth", "reauth", "reconfigure"}
    for language in LANGUAGES:
        config = texts(language)["config"]
        assert set(config["error"]) == errors, language
        assert set(config["abort"]) == aborts, language
        assert set(config["step"]) == forms, language
        assert set(config["step"]["cloud"]["data"]) == {str(key) for key in CLOUD_SCHEMA.schema}, language
        assert set(config["step"]["appliance"]["data"]) == {CONF_APPLIANCE}, language
        assert set(config["step"]["user"]["data"]) == {"address"}, language
