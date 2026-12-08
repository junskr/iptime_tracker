"""Shared fixtures for the ipTIME Tracker tests."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.config_entries import ConfigSubentryDataWithId
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_SCAN_INTERVAL, CONF_USERNAME

from custom_components.iptime_tracker.api import Station, UiMode
from custom_components.iptime_tracker.const import (
    CONF_CONSIDER_HOME,
    CONF_MACS,
    CONF_RSSI_THRESHOLD,
    CONF_UI_MODE,
    DOMAIN,
    SUBENTRY_DEVICE,
)


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> Iterator[None]:
    """Let Home Assistant load the integration under test."""
    yield


PHONE = Station("aa:bb:cc:dd:ee:01", "192.168.0.21", "5GHz", -48, "my-phone")
TABLET = Station("aa:bb:cc:dd:ee:02", "192.168.0.22", "2.4GHz", -70)
# The phone on the 2.4GHz network: iPhones use another private address there.
PHONE_2G = Station("aa:bb:cc:dd:ee:11", "192.168.0.31", "2.4GHz", -60, "my-phone")

USER_INPUT = {CONF_HOST: "192.168.0.1", CONF_USERNAME: "admin", CONF_PASSWORD: "secret"}


def device(subentry_id: str, title: str, *macs: str) -> ConfigSubentryDataWithId:
    """Describe a tracked device subentry."""
    return ConfigSubentryDataWithId(
        subentry_id=subentry_id,
        subentry_type=SUBENTRY_DEVICE,
        title=title,
        data={CONF_MACS: list(macs)},
        unique_id=None,
    )


PHONE_DEVICE = device("phone", "my-phone (aa:bb:cc:dd:ee:01)", PHONE.mac)
TABLET_DEVICE = device("tablet", f"ipTIME {TABLET.mac}", TABLET.mac)


def mock_entry(
    devices: list[ConfigSubentryDataWithId] | None = None, **options: Any
) -> MockConfigEntry:
    """Return a router entry tracking the phone and the tablet by default."""
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id="192.168.0.1",
        title="ipTIME 192.168.0.1",
        data=dict(USER_INPUT),
        options={
            CONF_SCAN_INTERVAL: 10,
            CONF_CONSIDER_HOME: 180,
            CONF_RSSI_THRESHOLD: 0,
            CONF_UI_MODE: "auto",
            **options,
        },
        subentries_data=[PHONE_DEVICE, TABLET_DEVICE] if devices is None else devices,
    )


@dataclass
class RouterState:
    """What the patched client returns; shared by every client instance."""

    stations: dict[str, Station] = field(default_factory=dict)
    error: Exception | None = None
    clients: list[FakeClient] = field(default_factory=list)


class FakeClient:
    """Replacement for IpTimeClient that never touches the network."""

    def __init__(
        self,
        state: RouterState,
        host: str,
        username: str,
        password: str,
        ui_mode: UiMode | None,
    ) -> None:
        self._state = state
        self.host = host
        self.username = username
        self.password = password
        self.ui_mode = ui_mode or UiMode.NEW
        self.model = "FAKE-AX1"
        self.mesh_enabled = False
        self.last_problem: str | None = None
        self.closed = False
        self.polls = 0

    def get_stations(self) -> dict[str, Station]:
        self.polls += 1
        if self._state.error is not None:
            raise self._state.error
        return dict(self._state.stations)

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def router() -> Iterator[RouterState]:
    """Patch the router client used by setup and the config flow."""
    state = RouterState(stations={PHONE.mac: PHONE, TABLET.mac: TABLET})

    def factory(host, username, password, *, ui_mode=None, timeout=8.0):
        client = FakeClient(state, host, username, password, ui_mode)
        state.clients.append(client)
        return client

    with (
        patch("custom_components.iptime_tracker.IpTimeClient", side_effect=factory),
        patch("custom_components.iptime_tracker.config_flow.IpTimeClient", side_effect=factory),
    ):
        yield state
