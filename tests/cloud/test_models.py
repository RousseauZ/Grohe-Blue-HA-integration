"""How the dashboard and the token answers are read: carefully, because the cloud's answers are not documented."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from fake_cloud import APPLIANCE_ID, LOCATION_ID, MEASURED_AT, ROOM_ID, blue_home
from grohe_cloud import Appliance, CloudResponseError, WaterType, parse_dashboard
from grohe_cloud.models import tokens_from_response


def dashboard(*appliances: Any, location: Any = LOCATION_ID, room: Any = ROOM_ID) -> dict[str, Any]:
    return {"locations": [{"id": location, "rooms": [{"id": room, "appliances": list(appliances)}]}]}


def test_a_blue_home_is_read() -> None:
    assert parse_dashboard(dashboard(blue_home())) == [
        Appliance(
            appliance_id=APPLIANCE_ID,
            location_id=LOCATION_ID,
            room_id=ROOM_ID,
            type=104,
            name="Kitchen tap",
            serial_number=f"SN-{APPLIANCE_ID}",
            firmware="01.02.03",
            online=True,
            update_available=False,
            remaining_filter=80.0,
            remaining_co2=60.0,
            measured_at=MEASURED_AT,
        )
    ]


def test_every_appliance_of_every_location_and_room_is_listed() -> None:
    data = {
        "locations": [
            {
                "id": "l1",
                "rooms": [{"id": "r1", "appliances": [blue_home("a")]}, {"id": "r2", "appliances": [blue_home("b")]}],
            },
            {"id": "l2", "rooms": [{"id": "r1", "appliances": [blue_home("c")]}]},
        ]
    }
    assert [(item.appliance_id, item.location_id, item.room_id) for item in parse_dashboard(data)] == [
        ("a", "l1", "r1"),
        ("b", "l1", "r2"),
        ("c", "l2", "r1"),
    ]


@pytest.mark.parametrize("data", [None, [], "x", 3])
def test_a_dashboard_that_is_not_an_object_is_an_error(data: Any) -> None:
    with pytest.raises(CloudResponseError):
        parse_dashboard(data)


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"locations": None},
        {"locations": "x"},
        {"locations": [None, 3, {"rooms": "x"}]},
        {"locations": [{"rooms": [{}]}]},
    ],
)
def test_a_dashboard_without_appliances_is_an_empty_list(data: dict[str, Any]) -> None:
    assert parse_dashboard(data) == []


@pytest.mark.parametrize(
    "appliance",
    [
        {"type": 104},  # no id
        {"appliance_id": "", "type": 104},
        {"appliance_id": "a"},  # no type
        {"appliance_id": "a", "type": "blue"},
        {"appliance_id": "a", "type": 104.5},
        {"appliance_id": True, "type": 104},
        "a",
        None,
    ],
)
def test_an_appliance_that_cannot_be_addressed_is_left_out(appliance: Any) -> None:
    assert parse_dashboard(dashboard(appliance)) == []


@pytest.mark.parametrize(("location", "room"), [(None, "r"), ("l", None), ("", "r"), (True, "r")])
def test_an_appliance_without_a_location_or_room_is_left_out(location: Any, room: Any) -> None:
    assert parse_dashboard(dashboard(blue_home(), location=location, room=room)) == []


def test_ids_may_be_numbers() -> None:
    [found] = parse_dashboard(dashboard({"appliance_id": 7, "type": "104"}, location=1, room=2))
    assert (found.appliance_id, found.location_id, found.room_id, found.type, found.name) == ("7", "1", "2", 104, "7")


@pytest.mark.parametrize(
    ("value", "online"),
    [(1, True), (0, False), (True, True), (False, False), ("1", True), ("0", False), ("true", True), (" False ", False),
     (2, None), ("maybe", None), (None, None), ([], None)],
)  # fmt: skip
def test_the_connection_status(value: Any, online: bool | None) -> None:
    appliance = blue_home()
    appliance["status"] = [{"type": "connection", "value": value}]
    assert parse_dashboard(dashboard(appliance))[0].online is online


def test_a_missing_status_is_not_known() -> None:
    appliance = blue_home()
    appliance["status"] = [{"type": "something else", "value": 1}, {"value": 1}, "x", None]
    [found] = parse_dashboard(dashboard(appliance))
    assert (found.online, found.update_available) == (None, None)
    del appliance["status"]
    assert parse_dashboard(dashboard(appliance))[0].online is None


@pytest.mark.parametrize(
    ("value", "expected"),
    [(80, 80.0), (12.5, 12.5), ("45", 45.0), ("4.5", 4.5), (True, None), ("full", None), (None, None),
     (float("nan"), None), (float("inf"), None), ([], None)],
)  # fmt: skip
def test_the_remaining_filter(value: Any, expected: float | None) -> None:
    assert parse_dashboard(dashboard(blue_home(remaining_filter=value)))[0].remaining_filter == expected


@pytest.mark.parametrize("data_latest", [None, {}, {"measurement": None}, {"measurement": []}, "x"])
def test_without_a_measurement_the_values_are_not_known(data_latest: Any) -> None:
    appliance = blue_home()
    appliance["data_latest"] = data_latest
    [found] = parse_dashboard(dashboard(appliance))
    assert (found.remaining_filter, found.remaining_co2, found.measured_at) == (None, None, None)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2026-12-05T08:00:00+00:00", datetime(2026, 12, 5, 8, 0, tzinfo=UTC)),
        ("2026-12-05T08:00:00Z", datetime(2026, 12, 5, 8, 0, tzinfo=UTC)),
        ("2026-12-05T08:00:00", datetime(2026, 12, 5, 8, 0, tzinfo=UTC)),  # without a zone: UTC
        ("2026-12-05T10:00:00+02:00", datetime(2026, 12, 5, 8, 0, tzinfo=UTC)),
        ("yesterday", None),
        (1764921600, None),
        (None, None),
    ],
)
def test_the_time_of_the_measurement(value: Any, expected: datetime | None) -> None:
    found = parse_dashboard(dashboard(blue_home(timestamp=value)))[0].measured_at
    assert found == expected and (found is None or found.utcoffset() is not None)


def test_the_water_types_are_the_cloud_s_tap_types() -> None:
    assert (WaterType.STILL, WaterType.MEDIUM, WaterType.SPARKLING) == (1, 2, 3)


def test_the_tokens_of_an_answer() -> None:
    tokens = tokens_from_response({"access_token": "a", "refresh_token": "r", "expires_in": 300})
    assert (tokens.access_token, tokens.refresh_token, tokens.expires_in) == ("a", "r", 300.0)


def test_an_answer_without_a_new_refresh_token_keeps_the_old_one() -> None:
    assert tokens_from_response({"access_token": "a"}, "old").refresh_token == "old"
    assert tokens_from_response({"access_token": "a", "refresh_token": ""}, "old").refresh_token == "old"


@pytest.mark.parametrize("expires_in", [None, 0, -5, "soon", True])
def test_an_unknown_lifetime_means_renew_before_the_next_use(expires_in: Any) -> None:
    assert tokens_from_response({"access_token": "a", "refresh_token": "r", "expires_in": expires_in}).expires_in == 0.0


@pytest.mark.parametrize(
    "data",
    [None, [], "x", {}, {"access_token": ""}, {"access_token": 3, "refresh_token": "r"}, {"access_token": "a"},
     {"access_token": "a", "refresh_token": 3}],
)  # fmt: skip
def test_an_unusable_token_answer_is_an_error(data: Any) -> None:
    with pytest.raises(CloudResponseError):
        tokens_from_response(data)
