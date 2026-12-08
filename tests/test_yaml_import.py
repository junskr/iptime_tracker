"""Tests for importing the YAML configuration of version 1.x."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest

from homeassistant.config_entries import SOURCE_IMPORT, ConfigEntryState
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_SCAN_INTERVAL,
    CONF_USERNAME,
    STATE_HOME,
    STATE_NOT_HOME,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component

from custom_components.iptime_tracker import device_tracker
from custom_components.iptime_tracker.api import IpTimeAuthError, IpTimeConnectionError
from custom_components.iptime_tracker.const import (
    CONF_CONSIDER_HOME,
    CONF_MACS,
    CONF_RSSI_THRESHOLD,
    CONF_UI_MODE,
    DOMAIN,
)

from .conftest import PHONE, PHONE_2G, TABLET, RouterState

FAILED_ISSUE = "yaml_import_failed_http_192_168_0_1"


def _yaml(**overrides: Any) -> dict[str, Any]:
    """Return a platform configuration as version 1.x documented it."""
    return {
        "platform": DOMAIN,
        "interval_seconds": 10,
        "iptime_url": "http://192.168.0.1/",
        "iptime_id": "admin",
        "iptime_pw": "secret",
        "targets": [
            {"name": "Phone", "mac": "AA:BB:CC:DD:EE:01"},
            # The same phone on another Wi-Fi network, written another way.
            {"name": "Phone", "mac": "aa-bb-cc-dd-ee-11"},
            {"name": "Tablet", "mac": "AA:BB:CC:DD:EE:02"},
        ],
        **overrides,
    }


async def _setup_scanner(
    hass: HomeAssistant, raw: dict[str, Any] | None = None, **overrides: Any
) -> None:
    """Run the platform setup as Home Assistant does after a restart."""
    config = device_tracker.PLATFORM_SCHEMA(raw if raw is not None else _yaml(**overrides))
    see = AsyncMock()
    assert await device_tracker.async_setup_scanner(hass, config, see)
    await hass.async_block_till_done()
    see.assert_not_called()


async def test_yaml_configuration_is_imported(
    hass: HomeAssistant,
    router: RouterState,
    issue_registry: ir.IssueRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    router.stations = {PHONE_2G.mac: PHONE_2G}
    assert await async_setup_component(hass, "device_tracker", {"device_tracker": [_yaml()]})
    await hass.async_block_till_done()
    assert "Error setting up platform" not in caplog.text

    [entry] = hass.config_entries.async_entries(DOMAIN)
    assert entry.source == SOURCE_IMPORT
    assert entry.title == "ipTIME 192.168.0.1"
    assert entry.unique_id == "192.168.0.1"
    assert entry.data == {CONF_HOST: "192.168.0.1", CONF_USERNAME: "admin", CONF_PASSWORD: "secret"}
    assert entry.options == {
        CONF_SCAN_INTERVAL: 10,
        # Away at the second missed poll, as in version 1.x.
        CONF_CONSIDER_HOME: 10,
        CONF_RSSI_THRESHOLD: -81,
        CONF_UI_MODE: "auto",
    }
    # Targets with the same name became one phone with both addresses.
    assert [
        (subentry.title, subentry.data[CONF_MACS]) for subentry in entry.subentries.values()
    ] == [("Phone", [PHONE.mac, PHONE_2G.mac]), ("Tablet", [TABLET.mac])]
    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get("device_tracker.phone").state == STATE_HOME
    assert hass.states.get("device_tracker.tablet").state == STATE_NOT_HOME

    issue = issue_registry.async_get_issue(DOMAIN, "deprecated_yaml")
    assert issue is not None
    assert issue.translation_key == "deprecated_yaml"
    assert issue.breaks_in_ha_version == "2027.5.0"
    assert issue_registry.async_get_issue(DOMAIN, FAILED_ISSUE) is None


async def test_yaml_configuration_is_imported_once(
    hass: HomeAssistant, router: RouterState, issue_registry: ir.IssueRegistry
) -> None:
    await _setup_scanner(hass)
    [entry] = hass.config_entries.async_entries(DOMAIN)
    hass.config_entries.async_update_entry(entry, options={**entry.options, CONF_CONSIDER_HOME: 60})
    await hass.async_block_till_done()
    logins = len(router.clients)

    # After the next restart the YAML is still there.
    await _setup_scanner(hass, targets=[{"name": "Other", "mac": "aa:bb:cc:dd:ee:99"}])

    [entry] = hass.config_entries.async_entries(DOMAIN)
    assert entry.options[CONF_CONSIDER_HOME] == 60
    assert [subentry.title for subentry in entry.subentries.values()] == ["Phone", "Tablet"]
    # The router was not asked again.
    assert len(router.clients) == logins
    assert issue_registry.async_get_issue(DOMAIN, "deprecated_yaml") is not None


@pytest.mark.parametrize(
    "error", [IpTimeConnectionError("down"), IpTimeAuthError("bad password")]
)
async def test_failed_import_is_reported_and_retried(
    hass: HomeAssistant,
    router: RouterState,
    issue_registry: ir.IssueRegistry,
    error: Exception,
    caplog: pytest.LogCaptureFixture,
) -> None:
    router.error = error
    await _setup_scanner(hass)

    assert hass.config_entries.async_entries(DOMAIN) == []
    issue = issue_registry.async_get_issue(DOMAIN, FAILED_ISSUE)
    assert issue is not None
    assert issue.translation_key == "yaml_import_failed"
    assert issue.translation_placeholders == {"host": "http://192.168.0.1/"}
    assert issue_registry.async_get_issue(DOMAIN, "deprecated_yaml") is None
    assert "Could not import the YAML configuration" in caplog.text
    assert "secret" not in caplog.text

    # The next restart tries again.
    router.error = None
    await _setup_scanner(hass)
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    assert issue_registry.async_get_issue(DOMAIN, FAILED_ISSUE) is None
    assert issue_registry.async_get_issue(DOMAIN, "deprecated_yaml") is not None


async def test_unusable_targets_are_skipped(
    hass: HomeAssistant, router: RouterState, caplog: pytest.LogCaptureFixture
) -> None:
    await _setup_scanner(
        hass,
        targets=[
            {"name": "Phone", "mac": "AA:BB:CC:DD:EE:01"},
            {"name": "Typo", "mac": "AA:BB:CC:DD:EE"},
            {"name": "Copy", "mac": "aa:bb:cc:dd:ee:01"},
            {"name": "Tablet", "mac": "AA:BB:CC:DD:EE:02"},
        ],
    )

    [entry] = hass.config_entries.async_entries(DOMAIN)
    assert [
        (subentry.title, subentry.data[CONF_MACS]) for subentry in entry.subentries.values()
    ] == [("Phone", [PHONE.mac]), ("Tablet", [TABLET.mac])]
    assert "AA:BB:CC:DD:EE is not a MAC address" in caplog.text
    assert "listed twice" in caplog.text


async def test_import_without_usable_targets_fails(
    hass: HomeAssistant, router: RouterState, issue_registry: ir.IssueRegistry
) -> None:
    await _setup_scanner(hass, targets=[{"name": "Typo", "mac": "not a mac"}])

    assert hass.config_entries.async_entries(DOMAIN) == []
    assert issue_registry.async_get_issue(DOMAIN, FAILED_ISSUE) is not None


@pytest.mark.parametrize(
    ("interval", "expected"),
    [(None, 5), (2, 5), (30, 30), (3600, 300)],
)
async def test_imported_interval(
    hass: HomeAssistant, router: RouterState, interval: int | None, expected: int
) -> None:
    raw = _yaml()
    if interval is None:
        del raw["interval_seconds"]
    else:
        raw["interval_seconds"] = interval
    await _setup_scanner(hass, raw)

    [entry] = hass.config_entries.async_entries(DOMAIN)
    assert entry.options[CONF_SCAN_INTERVAL] == expected
    assert entry.options[CONF_CONSIDER_HOME] == expected
