"""Full path through Home Assistant, the real client and the fake router.

Run separately (``pytest tests_e2e``): it switches on Home Assistant's
detection of blocking calls in the event loop for the whole process.
"""

from __future__ import annotations

from collections.abc import Iterator
import contextlib
from datetime import timedelta

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from homeassistant import block_async_io
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME, STATE_HOME, STATE_NOT_HOME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er

from custom_components.iptime_tracker.const import (
    CONF_MACS,
    CONF_TRACKED_DEVICES,
    DOMAIN,
    SUBENTRY_DEVICE,
)

from tests.fake_router import FakeRouter, FakeStation

PHONE = FakeStation("AA:BB:CC:DD:EE:01", "192.168.0.21", "5g", -48, "my-phone")
TABLET = FakeStation("AA:BB:CC:DD:EE:02", "192.168.0.22", "2g", -70)
# The phone on the 2.4GHz network, with its private address for that network.
PHONE_2G = FakeStation("AA:BB:CC:DD:EE:11", "192.168.0.31", "2g", -60, "my-phone")


@pytest.fixture
def fake_router(request: pytest.FixtureRequest, socket_enabled: None) -> Iterator[FakeRouter]:
    router = FakeRouter(request.param)
    router.stations = [PHONE, TABLET]
    router.start()
    yield router
    router.stop()


async def _poll(hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: int) -> None:
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.mark.parametrize("fake_router", ["new", "mobile", "legacy"], indirect=True)
async def test_setup_and_poll_through_http(
    hass: HomeAssistant,
    fake_router: FakeRouter,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _enable_blocking_call_detection()

    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_HOST: fake_router.host, CONF_USERNAME: "admin", CONF_PASSWORD: "secret"},
    )
    assert result["step_id"] == "devices"
    offered = {option["value"] for option in _select_options(result, CONF_TRACKED_DEVICES)}
    assert offered == {"aa:bb:cc:dd:ee:01", "aa:bb:cc:dd:ee:02"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TRACKED_DEVICES: ["aa:bb:cc:dd:ee:01", "aa:bb:cc:dd:ee:02"]}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]
    assert entry.state is ConfigEntryState.LOADED
    by_mac = {subentry.data[CONF_MACS][0]: subentry for subentry in entry.subentries.values()}

    registry = er.async_get(hass)
    phone_id = registry.async_get_entity_id(
        "device_tracker", DOMAIN, by_mac["aa:bb:cc:dd:ee:01"].subentry_id
    )
    tablet_id = registry.async_get_entity_id(
        "device_tracker", DOMAIN, by_mac["aa:bb:cc:dd:ee:02"].subentry_id
    )
    assert hass.states.get(phone_id).state == STATE_HOME
    assert hass.states.get(tablet_id).state == STATE_HOME

    # The phone moves to the 2.4GHz network with another private address;
    # add that address to the phone through the reconfigure flow.
    fake_router.stations = [PHONE_2G, TABLET]
    await _poll(hass, freezer, 10)
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_DEVICE),
        context={"source": "reconfigure", "subentry_id": by_mac["aa:bb:cc:dd:ee:01"].subentry_id},
    )
    assert "aa:bb:cc:dd:ee:11" in {option["value"] for option in _select_options(result, CONF_MACS)}
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_MACS: ["aa:bb:cc:dd:ee:01", "aa:bb:cc:dd:ee:11"]}
    )
    await hass.async_block_till_done()
    assert result["reason"] == "reconfigure_successful"
    assert hass.states.get(phone_id).state == STATE_HOME

    # The tablet leaves; the session expires in between.
    fake_router.stations = [PHONE_2G]
    fake_router.expire_sessions()
    for delta in (10, 170, 20):
        await _poll(hass, freezer, delta)
    assert hass.states.get(phone_id).state == STATE_HOME
    assert hass.states.get(phone_id).attributes["mac"] == "aa:bb:cc:dd:ee:11"
    assert hass.states.get(tablet_id).state == STATE_NOT_HOME
    # Config flow, setup, reload after the reconfigure, after the expiry.
    assert fake_router.logins == 4

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert "Detected blocking call" not in caplog.text


def _enable_blocking_call_detection() -> None:
    # An earlier test in this process may have enabled it already.
    with contextlib.suppress(RuntimeError):
        block_async_io.enable()


def _select_options(result, name: str) -> list[dict[str, str]]:
    for key, selector in result["data_schema"].schema.items():
        if str(key) == name:
            return selector.config["options"]
    raise AssertionError(f"no {name} selector")
