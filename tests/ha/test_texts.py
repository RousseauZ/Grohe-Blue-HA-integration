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
from fake_cloud import FakeCloud
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er

import custom_components.grohe_blue as integration
from custom_components.grohe_blue.cloud import WaterType
from custom_components.grohe_blue.config_flow import CONF_APPLIANCE, LOGIN_SCHEMA, OPTIONS_SCHEMA
from custom_components.grohe_blue.const import DOMAIN, RESULT_OPTIONS, WATER_TYPES

from .conftest import LAST_RESULT, STILL, press

PACKAGE = Path(integration.__file__).parent
LANGUAGES = ("en", "nl")
# The errors of the actions themselves come before a tap is chosen, so they name none.
ACTION_ERRORS = {"unknown_device", "choose_device", "no_tap"}
# What the code passes to the message of an error besides the name of the tap that every error of a tap carries.
PASSED = {"amount_out_of_range": {"amount", "min", "max"}, "rejected": {"status"}, "cloud_unreachable": {"error"}}
# The errors that are about the tap itself, and so must say which one.
NAMING = {"dispensing_disabled", "amount_out_of_range", "offline", "rejected", "cloud_error"}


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


def source(name: str) -> str:
    return (PACKAGE / name).read_text(encoding="utf-8")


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


def test_every_error_has_a_text_and_a_text_only_uses_what_the_code_passes() -> None:
    # Read from the source, so that a new error cannot be forgotten; adapt the patterns when the way of raising changes.
    of_a_tap = set(re.findall(r'self\._error\(\s*"(\w+)"', source("coordinator.py")))
    elsewhere = set(re.findall(r'translation_key="(\w+)"', source("coordinator.py") + source("__init__.py")))
    actions = set(re.findall(r'"(\w+)"', " ".join(re.findall(r"translation_key=(.+)", source("services.py")))))
    assert of_a_tap == {
        "dispensing_disabled",
        "amount_out_of_range",
        "offline",
        "login_required",
        "throttled",
        "unreachable",
        "rejected",
        "cloud_error",
    }
    assert elsewhere == {"login_required", "appliance_missing", "cloud_throttled", "cloud_unreachable"}
    assert actions == ACTION_ERRORS
    for language in LANGUAGES:
        messages = texts(language)["exceptions"]
        assert set(messages) == of_a_tap | elsewhere | ACTION_ERRORS, language
        for key, message in messages.items():
            allowed = ({"name"} if key in of_a_tap else set()) | PASSED.get(key, set())
            used = placeholders(message["message"])
            assert used <= allowed, f"{language}: {key} uses {used - allowed}"
            if key in NAMING:
                assert "name" in used, f"{language}: {key} does not name the tap"


@pytest.mark.parametrize(
    ("failure", "expected"),
    [({"status": 400}, "rejected"), ({"status": 503}, "unreachable")],
    ids=["rejected", "unreachable"],
)
async def test_an_error_is_translated_and_shows_in_english_in_the_log(
    hass: HomeAssistant, setup, cloud: FakeCloud, failure: dict, expected: str
) -> None:
    await setup()
    cloud.fail("command", **failure)
    with pytest.raises(HomeAssistantError) as raised:
        await press(hass, STILL)
    error = raised.value
    assert error.translation_domain == DOMAIN and error.translation_key == expected
    assert error.translation_placeholders["name"] == "Kitchen tap"
    # What the log and an automation trace show (always English), without a literal placeholder.
    assert str(error) == texts("en")["exceptions"][expected]["message"].format(
        **error.translation_placeholders
    ).removesuffix(".")
    assert "{" not in str(error)
    # What the frontend fills in, in the language of the person.
    for language in LANGUAGES:
        message = texts(language)["exceptions"][expected]["message"].format(**error.translation_placeholders)
        assert "{" not in message


async def test_an_offline_tap_is_named_in_the_error(hass: HomeAssistant, setup, cloud: FakeCloud) -> None:
    entry = await setup()
    cloud.set_status("connection", 0)
    await entry.runtime_data.async_refresh()
    with pytest.raises(HomeAssistantError) as raised:
        await hass.services.async_call(DOMAIN, "dispense", {"amount_ml": 200, "water_type": "still"}, blocking=True)
    assert str(raised.value).startswith("Kitchen tap is offline")
    for language in LANGUAGES:
        message = texts(language)["exceptions"]["offline"]["message"]
        assert "Kitchen tap" in message.format(**raised.value.translation_placeholders)


async def test_an_amount_out_of_range_names_the_tap_and_the_range(hass: HomeAssistant, setup) -> None:
    entry = await setup()
    with pytest.raises(ServiceValidationError) as raised:
        await entry.runtime_data.async_dispense(50, WaterType.STILL)
    # Home Assistant drops the full stop at the end of an error message.
    assert str(raised.value) == "50 ml is outside what Kitchen tap pours: 100 to 2000 ml"


async def test_every_entity_has_a_name_and_every_name_an_entity(hass: HomeAssistant, setup, cloud: FakeCloud) -> None:
    entry = await setup()
    await press(hass, STILL)
    registered = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    assert all(found.translation_key for found in registered)
    translated = {(found.domain, found.translation_key) for found in registered}
    shown = set(hass.states.get(LAST_RESULT).attributes)
    for language in LANGUAGES:
        entities = texts(language)["entity"]
        assert {(domain, key) for domain, keys in entities.items() for key in keys} == translated, language
        for domain, key in translated:
            assert entities[domain][key]["name"].strip(), f"{language}: {domain}.{key}"
        last_result = entities["sensor"]["last_result"]
        assert set(last_result["state"]) == set(RESULT_OPTIONS), language
        assert set(last_result["state_attributes"]) <= shown, language

    icons = json.loads(source("icons.json"))
    assert {(domain, key) for domain, keys in icons["entity"].items() for key in keys} <= translated
    assert set(icons["entity"]["sensor"]["last_result"]["state"]) <= set(RESULT_OPTIONS)
    wrong = {path: icon for path, icon in flat(icons).items() if not re.fullmatch(r"mdi:[a-z0-9-]+", icon)}
    assert not wrong


async def test_entity_names_in_dutch(hass: HomeAssistant, setup) -> None:
    hass.config.language = "nl"
    await setup()
    names = {found.entity_id: found.name for found in hass.states.async_all()}
    assert names["button.kitchen_tap_plat_water_tappen"] == "Kitchen tap Plat water tappen"
    assert names["button.kitchen_tap_licht_bruisend_water_tappen"] == "Kitchen tap Licht bruisend water tappen"
    assert names["button.kitchen_tap_bruisend_water_tappen"] == "Kitchen tap Bruisend water tappen"
    assert names["number.kitchen_tap_hoeveelheid"] == "Kitchen tap Hoeveelheid"
    assert names["sensor.kitchen_tap_laatste_resultaat"] == "Kitchen tap Laatste resultaat"
    assert names["sensor.kitchen_tap_resterend_filter"] == "Kitchen tap Resterend filter"
    assert names["binary_sensor.kitchen_tap_update_beschikbaar"] == "Kitchen tap Update beschikbaar"


def test_every_action_and_field_has_a_text_and_an_icon() -> None:
    described = yaml.safe_load(source("services.yaml"))
    icons = json.loads(source("icons.json"))["services"]
    assert set(icons) == set(described) == {"dispense"}
    options = described["dispense"]["fields"]["water_type"]["selector"]["select"]["options"]
    assert set(options) == set(WATER_TYPES)
    for language in LANGUAGES:
        actions = texts(language)["services"]
        assert set(actions) == set(described), language
        for name, action in described.items():
            assert set(actions[name]["fields"]) == set(action["fields"]), f"{language}: {name}"
        assert set(texts(language)["selector"]["water_type"]["options"]) == set(options), language


def test_the_action_describes_the_same_range_as_the_code() -> None:
    from custom_components.grohe_blue.const import AMOUNT_STEP_ML, MAX_AMOUNT_ML, MIN_AMOUNT_ML

    amount = yaml.safe_load(source("services.yaml"))["dispense"]["fields"]["amount_ml"]["selector"]["number"]
    assert (amount["min"], amount["max"], amount["step"]) == (MIN_AMOUNT_ML, MAX_AMOUNT_ML, AMOUNT_STEP_ML)


def test_every_outcome_of_the_forms_has_a_text() -> None:
    flow = source("config_flow.py")
    # Read from the source, so that a new outcome cannot be forgotten; adapt the patterns when the flow changes.
    errors = set(re.findall(r'^\s+return "(\w+)"$', flow, re.MULTILINE))  # what the check of a login returns
    errors |= set(re.findall(r'error = "(\w+)"', flow))
    assert errors == {"invalid_auth", "cloud_throttled", "cloud_unreachable", "cloud_unexpected", "no_appliances"}
    # The flow's own aborts, and the one Home Assistant makes in the integration's name.
    aborts = set(re.findall(r'reason="(\w+)"', flow)) | {"already_configured"}
    steps = set(re.findall(r"async def async_step_(\w+)\(", flow))
    # "reauth" shows no form of its own: it passes on to the next step. "init" is the one step of the options.
    forms = steps - {"reauth", "init"}
    login = {str(key) for key in LOGIN_SCHEMA.schema}
    for language in LANGUAGES:
        config = texts(language)["config"]
        assert set(config["error"]) == errors, language
        assert set(config["abort"]) == aborts, language
        assert set(config["step"]) == forms, language
        assert set(config["step"]["user"]["data"]) == login, language
        assert set(config["step"]["reauth_confirm"]["data"]) == login, language
        assert set(config["step"]["appliance"]["data"]) == {CONF_APPLIANCE}, language
        options = {str(key) for key in OPTIONS_SCHEMA.schema}
        assert set(texts(language)["options"]["step"]) == {"init"}, language
        assert set(texts(language)["options"]["step"]["init"]["data"]) == options, language
        assert set(texts(language)["options"]["step"]["init"]["data_description"]) == options, language
