"""Tests for the config, options, reauth and tracked device flows."""

from __future__ import annotations

from typing import Any

import pytest

from homeassistant.config_entries import (
    SOURCE_USER,
    ConfigEntry,
    ConfigEntryState,
)
from homeassistant.const import (
    CONF_HOST,
    CONF_NAME,
    CONF_PASSWORD,
    CONF_SCAN_INTERVAL,
    CONF_USERNAME,
    STATE_HOME,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResult, FlowResultType
from homeassistant.helpers import entity_registry as er

from custom_components.iptime_tracker.api import (
    IpTimeAuthError,
    IpTimeCaptchaError,
    IpTimeConnectionError,
    IpTimeProtocolError,
    Station,
)
from custom_components.iptime_tracker.const import (
    CONF_CONSIDER_HOME,
    CONF_MACS,
    CONF_MANUAL_MACS,
    CONF_RSSI_THRESHOLD,
    CONF_TRACKED_DEVICES,
    CONF_UI_MODE,
    DOMAIN,
    SUBENTRY_DEVICE,
)

from .conftest import (
    PHONE,
    PHONE_2G,
    PHONE_DEVICE,
    TABLET,
    USER_INPUT,
    RouterState,
    mock_entry,
)


async def _setup(hass: HomeAssistant, entry: ConfigEntry) -> None:
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def _field(result: FlowResult, name: str) -> Any:
    for key in result["data_schema"].schema:
        if str(key) == name:
            return key
    raise AssertionError(f"no field {name}")


def _offered(result: FlowResult, name: str) -> list[str]:
    return [option["value"] for option in result["data_schema"].schema[_field(result, name)].config["options"]]


def _suggested(result: FlowResult, name: str) -> Any:
    return (_field(result, name).description or {}).get("suggested_value")


def _tracker_names(hass: HomeAssistant) -> dict[str, str]:
    return {state.entity_id: state.name for state in hass.states.async_all("device_tracker")}


async def _start_device_flow(hass: HomeAssistant, entry: ConfigEntry) -> FlowResult:
    return await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_DEVICE), context={"source": SOURCE_USER}
    )


async def test_user_flow_creates_entry(hass: HomeAssistant, router: RouterState) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "devices"
    assert result["description_placeholders"] == {"count": "2"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_TRACKED_DEVICES: [PHONE.mac], CONF_MANUAL_MACS: "AA-BB-CC-00-00-99, aa:bb:cc:dd:ee:01"},
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "ipTIME 192.168.0.1"
    assert result["data"] == USER_INPUT
    assert result["options"] == {
        CONF_SCAN_INTERVAL: 5,
        CONF_CONSIDER_HOME: 5,
        CONF_RSSI_THRESHOLD: -81,
        CONF_UI_MODE: "auto",
    }
    entry = result["result"]
    assert entry.version == 1
    assert entry.unique_id == "192.168.0.1"
    assert entry.state is ConfigEntryState.LOADED
    # One tracked device per picked or typed MAC address.
    assert [
        (subentry.subentry_type, subentry.title, dict(subentry.data))
        for subentry in entry.subentries.values()
    ] == [
        (SUBENTRY_DEVICE, "my-phone (aa:bb:cc:dd:ee:01)", {CONF_MACS: [PHONE.mac]}),
        (SUBENTRY_DEVICE, "ipTIME aa:bb:cc:00:00:99", {CONF_MACS: ["aa:bb:cc:00:00:99"]}),
    ]
    assert _tracker_names(hass) == {
        "device_tracker.my_phone_aa_bb_cc_dd_ee_01": "my-phone (aa:bb:cc:dd:ee:01)",
        "device_tracker.iptime_aa_bb_cc_00_00_99": "ipTIME aa:bb:cc:00:00:99",
    }
    # The client used to validate the login was closed again.
    assert router.clients[0].closed


async def test_phones_with_the_same_host_name_get_distinct_names(
    hass: HomeAssistant, router: RouterState
) -> None:
    """iPhones with a private Wi-Fi address all report the host name iPhone."""
    first = Station("aa:bb:cc:dd:ee:41", "192.168.0.41", "5GHz", -50, "iPhone")
    second = Station("aa:bb:cc:dd:ee:42", "192.168.0.42", "5GHz", -50, "iPhone")
    router.stations = {first.mac: first, second.mac: second}

    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TRACKED_DEVICES: [first.mac, second.mac]}
    )
    await hass.async_block_till_done()

    assert _tracker_names(hass) == {
        "device_tracker.iphone_aa_bb_cc_dd_ee_41": "iPhone (aa:bb:cc:dd:ee:41)",
        "device_tracker.iphone_aa_bb_cc_dd_ee_42": "iPhone (aa:bb:cc:dd:ee:42)",
    }


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (IpTimeAuthError("bad"), "invalid_auth"),
        (IpTimeCaptchaError("captcha"), "captcha_required"),
        (IpTimeConnectionError("down"), "cannot_connect"),
        (IpTimeProtocolError("odd"), "unsupported_response"),
        (RuntimeError("boom"), "unknown"),
    ],
)
async def test_user_flow_errors_recover(
    hass: HomeAssistant, router: RouterState, error: Exception, expected: str
) -> None:
    router.error = error
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": expected}

    router.error = None
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["step_id"] == "devices"


async def test_user_flow_rejects_bad_host(hass: HomeAssistant, router: RouterState) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**USER_INPUT, CONF_HOST: "ftp://192.168.0.1"}
    )
    assert result["errors"] == {CONF_HOST: "invalid_host"}


async def test_devices_step_validation(hass: HomeAssistant, router: RouterState) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TRACKED_DEVICES: [], CONF_MANUAL_MACS: "not-a-mac"}
    )
    assert result["errors"] == {CONF_MANUAL_MACS: "invalid_mac"}
    # What was typed stays in the form.
    assert _suggested(result, CONF_MANUAL_MACS) == "not-a-mac"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TRACKED_DEVICES: [], CONF_MANUAL_MACS: ""}
    )
    assert result["errors"] == {"base": "no_devices"}


async def test_devices_step_without_connected_stations(
    hass: HomeAssistant, router: RouterState
) -> None:
    router.stations = {}
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["step_id"] == "devices"
    assert CONF_TRACKED_DEVICES not in {str(key) for key in result["data_schema"].schema}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_MANUAL_MACS: "aabbccddee01"}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    [subentry] = result["result"].subentries.values()
    assert subentry.title == f"ipTIME {PHONE.mac}"
    assert subentry.data[CONF_MACS] == [PHONE.mac]


async def test_already_configured(hass: HomeAssistant, router: RouterState) -> None:
    mock_entry().add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**USER_INPUT, CONF_HOST: "http://192.168.0.1/"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reauth_flow(
    hass: HomeAssistant, router: RouterState, caplog: pytest.LogCaptureFixture
) -> None:
    entry = mock_entry()
    await _setup(hass, entry)

    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    assert result["description_placeholders"]["host"] == "192.168.0.1"

    router.error = IpTimeAuthError("bad")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: "admin", CONF_PASSWORD: "wrong"}
    )
    assert result["errors"] == {"base": "invalid_auth"}

    router.error = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: "admin", CONF_PASSWORD: "new-secret"}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_PASSWORD] == "new-secret"
    assert entry.state is ConfigEntryState.LOADED
    # The running entry was reloaded with the new password by its update
    # listener, not by the flow (which Home Assistant 2026.12 refuses).
    assert router.clients[-1].password == "new-secret"
    assert "should use it for scheduling a reload" not in caplog.text


async def test_reauth_after_failed_setup(hass: HomeAssistant, router: RouterState) -> None:
    router.error = IpTimeAuthError("bad")
    entry = mock_entry()
    await _setup(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    [flow] = hass.config_entries.flow.async_progress()

    router.error = None
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {CONF_USERNAME: "admin", CONF_PASSWORD: "new-secret"}
    )
    await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"
    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get("device_tracker.my_phone_aa_bb_cc_dd_ee_01").state == STATE_HOME


async def test_options_flow_updates_settings(
    hass: HomeAssistant, router: RouterState
) -> None:
    entry = mock_entry()
    await _setup(hass, entry)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    # Tracked devices are managed as subentries, not here.
    assert {str(key) for key in result["data_schema"].schema} == {
        CONF_SCAN_INTERVAL,
        CONF_CONSIDER_HOME,
        CONF_RSSI_THRESHOLD,
        CONF_UI_MODE,
    }

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_SCAN_INTERVAL: 20,
            CONF_CONSIDER_HOME: 300,
            CONF_RSSI_THRESHOLD: -75,
            CONF_UI_MODE: "mobile",
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {
        CONF_SCAN_INTERVAL: 20,
        CONF_CONSIDER_HOME: 300,
        CONF_RSSI_THRESHOLD: -75,
        CONF_UI_MODE: "mobile",
    }
    assert entry.state is ConfigEntryState.LOADED
    # The entry reloaded with the new options.
    assert entry.runtime_data.update_interval.total_seconds() == 20
    assert router.clients[-1].ui_mode == "mobile"
    assert len(entry.subentries) == 2


async def test_add_device(
    hass: HomeAssistant, router: RouterState, entity_registry: er.EntityRegistry
) -> None:
    router.stations = {PHONE.mac: PHONE, TABLET.mac: TABLET, PHONE_2G.mac: PHONE_2G}
    entry = mock_entry([PHONE_DEVICE])
    await _setup(hass, entry)

    result = await _start_device_flow(hass, entry)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    # The phone is tracked already, so only the other stations are offered.
    assert sorted(_offered(result, CONF_MACS)) == sorted([TABLET.mac, PHONE_2G.mac])

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_MACS: [TABLET.mac]}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == f"ipTIME {TABLET.mac}"
    subentry = next(
        subentry for subentry in entry.subentries.values() if subentry.title == result["title"]
    )
    assert subentry.data[CONF_MACS] == [TABLET.mac]
    # The entry reloaded and created the tracker.
    entity_id = entity_registry.async_get_entity_id(
        "device_tracker", DOMAIN, subentry.subentry_id
    )
    assert hass.states.get(entity_id).state == STATE_HOME


async def test_add_device_with_name_and_typed_addresses(
    hass: HomeAssistant, router: RouterState
) -> None:
    entry = mock_entry([PHONE_DEVICE])
    await _setup(hass, entry)

    result = await _start_device_flow(hass, entry)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_NAME: " Guest phone ", CONF_MANUAL_MACS: "AA-BB-CC-DD-EE-21; aa:bb:cc:dd:ee:22"},
    )
    await hass.async_block_till_done()

    assert result["title"] == "Guest phone"
    assert result["data"] == {CONF_MACS: ["aa:bb:cc:dd:ee:21", "aa:bb:cc:dd:ee:22"]}
    assert "device_tracker.guest_phone" in _tracker_names(hass)


async def test_add_device_validation(hass: HomeAssistant, router: RouterState) -> None:
    entry = mock_entry([PHONE_DEVICE])
    await _setup(hass, entry)
    result = await _start_device_flow(hass, entry)

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_MANUAL_MACS: "nope"}
    )
    assert result["errors"] == {CONF_MANUAL_MACS: "invalid_mac"}

    result = await hass.config_entries.subentries.async_configure(result["flow_id"], {})
    assert result["errors"] == {"base": "no_devices"}

    # A MAC address belongs to one tracked device only.
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_NAME: "Copy", CONF_MANUAL_MACS: PHONE.mac.upper()}
    )
    assert result["errors"] == {"base": "mac_in_use"}
    assert _suggested(result, CONF_NAME) == "Copy"
    assert len(entry.subentries) == 1


async def test_add_device_while_router_is_down(
    hass: HomeAssistant, router: RouterState
) -> None:
    router.error = IpTimeConnectionError("down")
    entry = mock_entry([PHONE_DEVICE])
    await _setup(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_RETRY

    result = await _start_device_flow(hass, entry)
    # Without a poll there is no list to pick from.
    assert {str(key) for key in result["data_schema"].schema} == {CONF_NAME, CONF_MANUAL_MACS}
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_MANUAL_MACS: TABLET.mac}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert len(entry.subentries) == 2


async def test_change_device(
    hass: HomeAssistant, router: RouterState, entity_registry: er.EntityRegistry
) -> None:
    """Add the address a phone uses on the other network and rename it."""
    router.stations = {PHONE.mac: PHONE, PHONE_2G.mac: PHONE_2G}
    entry = mock_entry([PHONE_DEVICE])
    await _setup(hass, entry)
    entity_id = entity_registry.async_get_entity_id("device_tracker", DOMAIN, "phone")

    result = await entry.start_subentry_reconfigure_flow(hass, "phone")
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert _suggested(result, CONF_NAME) == "my-phone (aa:bb:cc:dd:ee:01)"
    assert _suggested(result, CONF_MACS) == [PHONE.mac]
    assert sorted(_offered(result, CONF_MACS)) == sorted([PHONE.mac, PHONE_2G.mac])

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_NAME: "Phone A", CONF_MACS: [PHONE.mac, PHONE_2G.mac]}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    subentry = entry.subentries["phone"]
    assert subentry.title == "Phone A"
    assert subentry.data[CONF_MACS] == [PHONE.mac, PHONE_2G.mac]
    assert entry.state is ConfigEntryState.LOADED
    # Same entity, new name.
    assert entity_registry.async_get_entity_id("device_tracker", DOMAIN, "phone") == entity_id
    assert hass.states.get(entity_id).name == "Phone A"


async def test_change_device_keeps_addresses_that_are_away(
    hass: HomeAssistant, router: RouterState
) -> None:
    router.stations = {}
    entry = mock_entry(
        [PHONE_DEVICE, {**PHONE_DEVICE, "subentry_id": "tablet", "title": "Tab", "data": {CONF_MACS: [TABLET.mac]}}]
    )
    await _setup(hass, entry)

    result = await entry.start_subentry_reconfigure_flow(hass, "phone")
    # Its own address is offered although it is not connected; the tablet's is not.
    assert _offered(result, CONF_MACS) == [PHONE.mac]

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_MACS: [PHONE.mac], CONF_MANUAL_MACS: TABLET.mac}
    )
    assert result["errors"] == {"base": "mac_in_use"}

    # Clearing the name falls back to the generated one.
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_NAME: "", CONF_MACS: [PHONE.mac]}
    )
    await hass.async_block_till_done()
    assert result["reason"] == "reconfigure_successful"
    assert entry.subentries["phone"].title == f"ipTIME {PHONE.mac}"
