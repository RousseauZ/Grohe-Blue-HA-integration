"""The command and response format, checked against fixed vectors.

The signatures below were computed independently with
``printf '%s' MESSAGE | openssl dgst -sha256 -hmac 'secret-key' -binary | base64``.
"""

from __future__ import annotations

import pytest
from bluelink.protocol import (
    READ_CHAR_UUID,
    SERVICE_UUID,
    WRITE_CHAR_UUID,
    Credentials,
    Response,
    WaterType,
    build_dispense,
    build_stop,
    parse_response,
    predicted_duration,
)
from fake_tap import KEY, USER_ID

CREDENTIALS = Credentials(USER_ID, KEY)


def test_uuids_are_the_ones_of_the_reference() -> None:
    assert SERVICE_UUID == "33f31bba-9782-43e2-b7d0-2439e8dbb0f1"
    assert WRITE_CHAR_UUID == "00001705-0000-1000-8000-00805f9b34fb"
    assert READ_CHAR_UUID == "00001706-0000-1000-8000-00805f9b34fb"


def test_water_types_are_the_taste_numbers() -> None:
    assert (WaterType.STILL, WaterType.MEDIUM, WaterType.SPARKLING) == (1, 2, 3)


def test_dispense_command_matches_an_independent_hmac() -> None:
    assert build_dispense(CREDENTIALS, 1764684000, 500, WaterType.SPARKLING) == (
        b"11111111-2222-3333-4444-555555555555:1764684000:500:3:QSpxA/lUgsBiGIzQZzY5KQhgwEJ5PDV4U1yRyL3WIqU="
    )


def test_stop_is_amount_zero_and_taste_zero() -> None:
    assert build_stop(CREDENTIALS, 1764684000) == (
        b"11111111-2222-3333-4444-555555555555:1764684000:0:0:thN14Nsa3q75wzDNo3yrvtxrNOX6X8rBMbFx2jCSyjs="
    )


def test_whitespace_in_the_key_is_dropped_more_widely_than_by_the_reference() -> None:
    # mbedtls_base64_decode would refuse the leading space; the port drops whitespace anywhere.
    spaced = Credentials(USER_ID, f" {KEY[:4]}\n{KEY[4:]} ")
    assert build_stop(spaced, 1764684000) == build_stop(CREDENTIALS, 1764684000)


@pytest.mark.parametrize("key", [KEY.rstrip("="), KEY + "=="])
def test_a_key_with_wrong_padding_is_refused(key: str) -> None:
    # Stricter than the reference, whose decoder accepts some of these: the port takes only canonical base64.
    with pytest.raises(ValueError, match="base64"):
        build_stop(Credentials(USER_ID, key), 1764684000)


@pytest.mark.parametrize(
    ("credentials", "reason"),
    [
        (Credentials(USER_ID, "not base64!"), "base64"),
        (Credentials(USER_ID, ""), "empty"),
        (Credentials("a:b", KEY), "colon"),
        (Credentials("", KEY), "empty"),
    ],
)
def test_unusable_credentials_are_refused(credentials: Credentials, reason: str) -> None:
    with pytest.raises(ValueError, match=reason):
        build_stop(credentials, 1764684000)


@pytest.mark.parametrize("amount", [0, 99, 2001, -5])
def test_amounts_outside_the_dial_range_are_refused(amount: int) -> None:
    with pytest.raises(ValueError, match="amount"):
        build_dispense(CREDENTIALS, 1764684000, amount, WaterType.STILL)


def test_only_still_medium_and_sparkling_are_dispensed() -> None:
    with pytest.raises(ValueError, match="water type"):
        build_dispense(CREDENTIALS, 1764684000, 500, WaterType.UNKNOWN)


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (b"1764684001:0", Response(1764684001, 0)),
        (b"1764684001:1", Response(1764684001, 1)),
        (b"5:42", Response(5, 42)),
        (b"", None),
        (b"1764684001", None),
        (b"1:2:3", None),
        (b":0", None),
        (b"1:", None),
        (b"1:0\n", None),
        (b"1 :0", None),
        (b" :0", None),
        (b"+:0", None),
        (b"1:2\x000", None),
        (b"\xff\xfe", None),
        # As std::strtol reads a field in the reference: leading whitespace and a sign.
        (b"-1:0", Response(-1, 0)),
        (b" 1764684001:0", Response(1764684001, 0)),
        (b"\t+1764684001:\n-1", Response(1764684001, -1)),
        # The reference's buffer holds up to 252 bytes.
        (b"0" * 250 + b":0", Response(0, 0)),
        (b"0" * 251 + b":0", None),
    ],
)
def test_responses_are_two_integer_fields(payload: bytes, expected: Response | None) -> None:
    assert parse_response(payload) == expected


def test_response_names() -> None:
    assert Response(1, 0).success and Response(1, 0).name == "success"
    assert Response(1, 1).name == "invalid_hmac" and not Response(1, 1).success
    assert Response(1, 4).name == "appliance_internal_error"
    assert Response(1, 9).name == "unknown_9"


def test_pour_time_model_of_the_reference() -> None:
    assert predicted_duration(500, WaterType.MEDIUM) == pytest.approx(13.015)  # measured 13.40 s on hardware
    assert predicted_duration(1000, WaterType.STILL) == pytest.approx(30.52)
    assert predicted_duration(100, WaterType.SPARKLING) == pytest.approx(5.346)
