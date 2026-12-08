"""Tests for setup, tracker states and diagnostics."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import (
    CONF_PASSWORD,
    CONF_USERNAME,
    STATE_HOME,
    STATE_NOT_HOME,
    STATE_UNAVAILABLE,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er, restore_state as rs
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from custom_components.iptime_tracker.api import (
    IpTimeAuthError,
    IpTimeConnectionError,
    Station,
)
from custom_components.iptime_tracker.const import (
    CONF_CONSIDER_HOME,
    CONF_RSSI_THRESHOLD,
    DOMAIN,
)
from custom_components.iptime_tracker.diagnostics import (
    async_get_config_entry_diagnostics,
)

from .conftest import (
    PHONE,
    PHONE_2G,
    TABLET,
    RouterState,
    device,
    mock_entry,
)

SCAN = timedelta(seconds=10)
PHONE_ENTITY = "device_tracker.my_phone_aa_bb_cc_dd_ee_01"


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def _poll(hass: HomeAssistant, freezer: FrozenDateTimeFactory, delta=SCAN) -> None:
    freezer.tick(delta)
    async_fire_time_changed(hass)
    # Scheduled coordinator refreshes run as background tasks.
    await hass.async_block_till_done(wait_background_tasks=True)


def _entity_id(hass: HomeAssistant, subentry_id: str) -> str:
    entity_id = er.async_get(hass).async_get_entity_id("device_tracker", DOMAIN, subentry_id)
    assert entity_id is not None
    return entity_id


async def _restore_states(
    hass: HomeAssistant, hass_storage: dict[str, Any], states: list[State]
) -> None:
    """Load states as if Home Assistant saved them before a restart.

    mock_restore_cache of the 2026.10 test harness fills a field that the
    2026.11 restore state helper no longer reads, so the states are loaded
    from storage the regular way.
    """
    hass_storage[rs.STORAGE_KEY] = {
        "version": rs.STORAGE_VERSION,
        "key": rs.STORAGE_KEY,
        "data": [
            {"state": state.as_dict(), "last_seen": dt_util.utcnow().isoformat()}
            for state in states
        ],
    }
    await rs.async_get(hass).async_load()


async def test_trackers_report_router_presence(
    hass: HomeAssistant, router: RouterState, entity_registry: er.EntityRegistry
) -> None:
    router.stations = {PHONE.mac: PHONE}
    await _setup(hass, mock_entry())

    phone_id = _entity_id(hass, "phone")
    # Named after the host name and MAC address, so phones that are all
    # called "iPhone" can be told apart.
    assert phone_id == PHONE_ENTITY
    phone = hass.states.get(phone_id)
    assert phone.state == STATE_HOME
    assert phone.name == "my-phone (aa:bb:cc:dd:ee:01)"
    assert phone.attributes["source_type"] == "router"
    assert phone.attributes["tracking_type"] == "connection"
    assert phone.attributes["in_zones"] == ["zone.home"]
    assert phone.attributes["ip"] == "192.168.0.21"
    assert phone.attributes["mac"] == PHONE.mac
    assert phone.attributes["host_name"] == "my-phone"
    # Only stable attributes, so the recorder does not store every poll.
    assert set(phone.attributes) <= {
        "source_type", "tracking_type", "in_zones", "ip", "mac", "host_name", "friendly_name",
    }

    tablet_id = _entity_id(hass, "tablet")
    assert hass.states.get(tablet_id).state == STATE_NOT_HOME
    # The stored name does not depend on the device being connected.
    assert hass.states.get(tablet_id).name == f"ipTIME {TABLET.mac}"

    registry_entry = entity_registry.async_get(tablet_id)
    assert registry_entry.disabled_by is None
    assert registry_entry.device_id is None
    assert registry_entry.config_subentry_id == "tablet"


async def test_consider_home_delays_away(
    hass: HomeAssistant, router: RouterState, freezer: FrozenDateTimeFactory
) -> None:
    await _setup(hass, mock_entry())
    phone_id = _entity_id(hass, "phone")
    assert hass.states.get(phone_id).state == STATE_HOME

    router.stations = {TABLET.mac: TABLET}
    await _poll(hass, freezer)
    await _poll(hass, freezer, timedelta(seconds=150))
    assert hass.states.get(phone_id).state == STATE_HOME

    await _poll(hass, freezer, timedelta(seconds=30))
    assert hass.states.get(phone_id).state == STATE_NOT_HOME

    # Coming back is immediate.
    router.stations = {PHONE.mac: PHONE}
    await _poll(hass, freezer)
    assert hass.states.get(phone_id).state == STATE_HOME


async def test_phone_stays_home_while_switching_networks(
    hass: HomeAssistant, router: RouterState, freezer: FrozenDateTimeFactory
) -> None:
    """A phone with one MAC address per network is home on any of them."""
    router.stations = {PHONE.mac: PHONE}
    await _setup(
        hass,
        mock_entry(
            [device("phone", "Phone", PHONE.mac, PHONE_2G.mac)], **{CONF_CONSIDER_HOME: 30}
        ),
    )
    phone_id = _entity_id(hass, "phone")
    assert hass.states.get(phone_id).state == STATE_HOME
    last_changed = hass.states.get(phone_id).last_changed

    # The phone joins the 2.4GHz network and shows its other address there,
    # for longer than consider_home.
    router.stations = {PHONE_2G.mac: PHONE_2G}
    for _ in range(6):
        await _poll(hass, freezer)
    state = hass.states.get(phone_id)
    assert state.state == STATE_HOME
    assert state.last_changed == last_changed
    assert state.attributes["mac"] == PHONE_2G.mac
    assert state.attributes["ip"] == PHONE_2G.ip

    # Back on the 5GHz network.
    router.stations = {PHONE.mac: PHONE}
    for _ in range(6):
        await _poll(hass, freezer)
    assert hass.states.get(phone_id).state == STATE_HOME
    assert hass.states.get(phone_id).last_changed == last_changed

    # Away only once none of its addresses was seen for consider_home.
    router.stations = {}
    await _poll(hass, freezer, timedelta(seconds=30))
    assert hass.states.get(phone_id).state == STATE_HOME
    await _poll(hass, freezer)
    state = hass.states.get(phone_id)
    assert state.state == STATE_NOT_HOME
    # The last known address is kept while the phone is away.
    assert state.attributes["mac"] == PHONE.mac

    # Coming back on either network is immediate.
    router.stations = {PHONE_2G.mac: PHONE_2G}
    await _poll(hass, freezer)
    assert hass.states.get(phone_id).state == STATE_HOME


async def test_reload_keeps_phone_home_for_the_grace_period(
    hass: HomeAssistant, router: RouterState, freezer: FrozenDateTimeFactory
) -> None:
    """Changing a setting must not mark a briefly missing phone away."""
    entry = mock_entry(**{CONF_CONSIDER_HOME: 30})
    await _setup(hass, entry)
    phone_id = _entity_id(hass, "phone")
    assert hass.states.get(phone_id).state == STATE_HOME

    # The phone is missing from the first poll after the reload.
    router.stations = {TABLET.mac: TABLET}
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(phone_id).state == STATE_HOME

    await _poll(hass, freezer, timedelta(seconds=30))
    assert hass.states.get(phone_id).state == STATE_HOME
    await _poll(hass, freezer)
    assert hass.states.get(phone_id).state == STATE_NOT_HOME

    # A phone that was away stays away after a reload.
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(phone_id).state == STATE_NOT_HOME


async def test_restart_keeps_phone_home_for_the_grace_period(
    hass: HomeAssistant,
    router: RouterState,
    freezer: FrozenDateTimeFactory,
    hass_storage: dict[str, Any],
) -> None:
    await _restore_states(
        hass,
        hass_storage,
        [
            State(PHONE_ENTITY, STATE_HOME),
            State(f"device_tracker.iptime_{TABLET.mac.replace(':', '_')}", STATE_NOT_HOME),
        ],
    )
    router.stations = {}
    await _setup(hass, mock_entry(**{CONF_CONSIDER_HOME: 30}))

    assert _entity_id(hass, "phone") == PHONE_ENTITY
    assert hass.states.get(PHONE_ENTITY).state == STATE_HOME
    assert hass.states.get(_entity_id(hass, "tablet")).state == STATE_NOT_HOME

    await _poll(hass, freezer, timedelta(seconds=40))
    assert hass.states.get(PHONE_ENTITY).state == STATE_NOT_HOME


async def test_short_outages_keep_state(
    hass: HomeAssistant, router: RouterState, freezer: FrozenDateTimeFactory
) -> None:
    await _setup(hass, mock_entry(**{CONF_CONSIDER_HOME: 15}))
    phone_id = _entity_id(hass, "phone")
    last_changed = hass.states.get(phone_id).last_changed

    router.error = IpTimeConnectionError("router unreachable")
    for _ in range(3):
        await _poll(hass, freezer)
        state = hass.states.get(phone_id)
        # Not marked away although the outage outlasts consider_home.
        assert state.state == STATE_HOME
        assert state.last_changed == last_changed

    await _poll(hass, freezer)
    assert hass.states.get(phone_id).state == STATE_UNAVAILABLE

    # After giving up, the next attempt waits longer than the scan interval.
    router.error = None
    await _poll(hass, freezer)
    assert hass.states.get(phone_id).state == STATE_UNAVAILABLE
    await _poll(hass, freezer, timedelta(seconds=60))
    assert hass.states.get(phone_id).state == STATE_HOME


async def test_rejected_login_starts_reauth(
    hass: HomeAssistant, router: RouterState, freezer: FrozenDateTimeFactory
) -> None:
    await _setup(hass, mock_entry())

    router.error = IpTimeAuthError("password changed")
    await _poll(hass, freezer)

    flows = hass.config_entries.flow.async_progress()
    assert [flow["context"]["source"] for flow in flows] == [SOURCE_REAUTH]
    polls = router.clients[-1].polls
    # Polling stops instead of retrying the rejected login.
    await _poll(hass, freezer, timedelta(minutes=5))
    assert router.clients[-1].polls == polls


async def test_setup_retries_when_router_is_down(
    hass: HomeAssistant, router: RouterState
) -> None:
    router.error = IpTimeConnectionError("down")
    entry = mock_entry()
    await _setup(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert router.clients[0].closed


async def test_setup_with_wrong_password(hass: HomeAssistant, router: RouterState) -> None:
    router.error = IpTimeAuthError("bad")
    entry = mock_entry()
    await _setup(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert [flow["context"]["source"] for flow in hass.config_entries.flow.async_progress()] == [
        SOURCE_REAUTH
    ]


async def test_deleting_a_device_removes_its_tracker(
    hass: HomeAssistant, router: RouterState, entity_registry: er.EntityRegistry
) -> None:
    entry = mock_entry()
    await _setup(hass, entry)
    tablet_id = _entity_id(hass, "tablet")

    assert hass.config_entries.async_remove_subentry(entry, "tablet")
    await hass.async_block_till_done()

    assert entity_registry.async_get(tablet_id) is None
    assert hass.states.get(tablet_id) is None
    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get(_entity_id(hass, "phone")).state == STATE_HOME


async def test_weak_signal_counts_as_missing(hass: HomeAssistant, router: RouterState) -> None:
    await _setup(hass, mock_entry(**{CONF_RSSI_THRESHOLD: -60, CONF_CONSIDER_HOME: 0}))
    assert hass.states.get(_entity_id(hass, "phone")).state == STATE_HOME
    assert hass.states.get(_entity_id(hass, "tablet")).state == STATE_NOT_HOME


async def test_person_prefers_router_over_gps(hass: HomeAssistant, router: RouterState) -> None:
    await _setup(hass, mock_entry())
    phone_id = _entity_id(hass, "phone")
    hass.states.async_set(
        "device_tracker.phone_gps",
        STATE_NOT_HOME,
        {"source_type": "gps", "latitude": 10.0, "longitude": 20.0, "gps_accuracy": 10},
    )
    assert await async_setup_component(
        hass,
        "person",
        {"person": [{"id": "owner", "name": "Owner", "device_trackers": [phone_id, "device_tracker.phone_gps"]}]},
    )
    await hass.async_block_till_done()

    # The GPS update is newer, but the router's "home" wins.
    hass.states.async_set(
        "device_tracker.phone_gps",
        STATE_NOT_HOME,
        {"source_type": "gps", "latitude": 10.1, "longitude": 20.1, "gps_accuracy": 10},
    )
    await hass.async_block_till_done()
    assert hass.states.get("person.owner").state == STATE_HOME


async def test_unload_closes_client(hass: HomeAssistant, router: RouterState) -> None:
    entry = mock_entry()
    await _setup(hass, entry)
    client = entry.runtime_data.client

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert client.closed


async def test_diagnostics(hass: HomeAssistant, router: RouterState) -> None:
    other = Station("11:22:33:44:55:66", "192.168.0.40", "5GHz", -55, "neighbour-tv")
    router.stations = {PHONE.mac: PHONE, other.mac: other}
    entry = mock_entry(
        [device("phone", "Phone", PHONE.mac, PHONE_2G.mac), device("tablet", "Tablet", TABLET.mac)]
    )
    await _setup(hass, entry)

    result = await async_get_config_entry_diagnostics(hass, entry)

    assert result["entry"]["version"] == 1
    assert result["entry"]["data"][CONF_PASSWORD] == "**REDACTED**"
    assert result["entry"]["data"][CONF_USERNAME] == "**REDACTED**"
    assert result["devices"] == [
        {"name": "Phone", "macs": [PHONE.mac, PHONE_2G.mac]},
        {"name": "Tablet", "macs": [TABLET.mac]},
    ]
    assert result["router"]["ui_mode"] == "new"
    assert result["polling"]["last_update_success"] is True
    assert set(result["polling"]["last_seen"]) == {PHONE.mac}
    by_mac = {station["mac"]: station for station in result["stations"]}
    assert by_mac[PHONE.mac]["hostname"] == "my-phone"
    untracked = by_mac["11:22:33:xx:xx:xx"]
    assert untracked["tracked"] is False
    assert untracked["ip"] is None
    assert untracked["hostname"] is None
