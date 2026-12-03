"""The one-time login, without Home Assistant around it."""

from __future__ import annotations

import pytest

from custom_components.grohe_blue.cloud import (
    CloudError,
    appliances_from_dashboard,
    form_action,
    user_id_from_token,
)

from .conftest import jwt_with_sub


def test_form_action_is_made_absolute_and_unescaped() -> None:
    html = '<form id="kc-form-login" action="/auth/x?a=1&amp;b=2" method="post">'
    assert form_action(html, "https://idp2-apigw.cloud.grohe.com/v3/iot/oidc/login") == (
        "https://idp2-apigw.cloud.grohe.com/auth/x?a=1&b=2"
    )


def test_a_page_without_a_form() -> None:
    with pytest.raises(CloudError):
        form_action("<html></html>", "https://example.com/")


def test_user_id_is_the_sub_claim() -> None:
    assert user_id_from_token(jwt_with_sub("abc-123")) == "abc-123"


@pytest.mark.parametrize("token", ["", "x", "a.!!!.c", jwt_with_sub("")])
def test_tokens_without_a_sub(token: str) -> None:
    with pytest.raises(CloudError):
        user_id_from_token(token)


@pytest.mark.parametrize(
    "dashboard",
    [
        {},
        {"locations": None},
        {"locations": "x"},
        {"locations": [None, 1, "x"]},
        {"locations": [{"rooms": "x"}, {"rooms": [None, {"appliances": None}, {"appliances": [None, "x", 1]}]}]},
        {"locations": [{"rooms": [{"appliances": [{"appliance_id": "a", "presharedkey": 5}, {"presharedkey": ""}]}]}]},
    ],
)
def test_a_dashboard_of_another_shape_gives_no_appliances(dashboard: dict) -> None:
    assert appliances_from_dashboard(dashboard) == []


@pytest.mark.parametrize("dashboard", [None, [], "x"])
def test_a_dashboard_that_is_not_an_object(dashboard: object) -> None:
    with pytest.raises(CloudError):
        appliances_from_dashboard(dashboard)


def test_an_appliance_among_entries_of_another_shape_is_found() -> None:
    appliance = {"appliance_id": "a", "presharedkey": "k"}
    dashboard = {"locations": [None, {"rooms": "x"}, {"rooms": [None, {"appliances": [1, appliance]}]}]}
    assert [(a.appliance_id, a.preshared_key) for a in appliances_from_dashboard(dashboard)] == [("a", "k")]


def test_only_appliances_with_a_key_are_returned() -> None:
    dashboard = {
        "locations": [
            {"rooms": [{"appliances": [{"appliance_id": "sense"}, {"appliance_id": "b", "presharedkey": "k"}]}]},
            {"rooms": [{"appliances": [{"appliance_id": "c", "name": "Office", "presharedkey": "l"}]}]},
            {"rooms": None},
        ]
    }
    found = appliances_from_dashboard(dashboard)
    assert [(a.appliance_id, a.name, a.preshared_key) for a in found] == [("b", "b", "k"), ("c", "Office", "l")]
