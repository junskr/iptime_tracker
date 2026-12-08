"""Router based presence trackers for ipTIME Tracker."""

from __future__ import annotations

from datetime import timedelta
import logging
from typing import override

import probatio as vol

from homeassistant.components.device_tracker import (
    CONF_SCAN_INTERVAL as CONF_INTERVAL_SECONDS,
    PLATFORM_SCHEMA as DEVICE_TRACKER_PLATFORM_SCHEMA,
    AsyncSeeCallback,
    ScannerEntity,
)
from homeassistant.config_entries import SOURCE_IMPORT, ConfigSubentry
from homeassistant.const import (
    CONF_HOST,
    CONF_NAME,
    CONF_PASSWORD,
    CONF_SCAN_INTERVAL,
    CONF_USERNAME,
    STATE_NOT_HOME,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import config_validation as cv, issue_registry as ir
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import slugify

from .api import Station
from .const import (
    CONF_CONSIDER_HOME,
    CONF_MACS,
    CONF_TARGETS,
    CONF_YAML_ID,
    CONF_YAML_MAC,
    CONF_YAML_PASSWORD,
    CONF_YAML_URL,
    DEFAULT_CONSIDER_HOME,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    SUBENTRY_DEVICE,
)
from .coordinator import IpTimeConfigEntry, IpTimeCoordinator

_LOGGER = logging.getLogger(__name__)

# The coordinator does all I/O.
PARALLEL_UPDATES = 0

# The YAML configuration of version 1.x; it is only read to import it.
PLATFORM_SCHEMA = DEVICE_TRACKER_PLATFORM_SCHEMA.extend(
    {
        vol.Required(CONF_YAML_URL): cv.string,
        vol.Required(CONF_YAML_ID): cv.string,
        vol.Required(vol.Secret(CONF_YAML_PASSWORD)): cv.string,
        vol.Required(CONF_TARGETS): vol.All(
            cv.ensure_list,
            [
                {
                    vol.Required(CONF_NAME): cv.string,
                    vol.Required(CONF_YAML_MAC): cv.string,
                }
            ],
        ),
    }
)


async def async_setup_scanner(
    hass: HomeAssistant,
    config: ConfigType,
    async_see: AsyncSeeCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> bool:
    """Import the YAML configuration of version 1.x into a config entry.

    The trackers then come from the config entry; nothing is reported
    through the legacy device tracker.
    """
    host = config[CONF_YAML_URL]
    interval: timedelta | None = config.get(CONF_INTERVAL_SECONDS)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={
            CONF_HOST: host,
            CONF_USERNAME: config[CONF_YAML_ID],
            CONF_PASSWORD: config[CONF_YAML_PASSWORD],
            CONF_SCAN_INTERVAL: (
                int(interval.total_seconds()) if interval else DEFAULT_SCAN_INTERVAL
            ),
            CONF_TARGETS: [
                {CONF_NAME: target[CONF_NAME], CONF_YAML_MAC: target[CONF_YAML_MAC]}
                for target in config[CONF_TARGETS]
            ],
        },
    )

    failed_issue = f"yaml_import_failed_{slugify(host)}"
    if result["type"] is FlowResultType.ABORT and result["reason"] != "already_configured":
        _LOGGER.warning(
            "Could not import the YAML configuration for the router at %s: %s",
            host,
            result["reason"],
        )
        ir.async_create_issue(
            hass,
            DOMAIN,
            failed_issue,
            is_fixable=False,
            issue_domain=DOMAIN,
            severity=ir.IssueSeverity.ERROR,
            translation_key="yaml_import_failed",
            translation_placeholders={"host": host},
        )
        return True

    ir.async_delete_issue(hass, DOMAIN, failed_issue)
    ir.async_create_issue(
        hass,
        DOMAIN,
        "deprecated_yaml",
        breaks_in_ha_version="2027.5.0",
        is_fixable=False,
        issue_domain=DOMAIN,
        severity=ir.IssueSeverity.WARNING,
        translation_key="deprecated_yaml",
    )
    return True


async def async_setup_entry(
    hass: HomeAssistant,
    entry: IpTimeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create one tracker per tracked phone."""
    coordinator = entry.runtime_data
    for subentry in entry.subentries.values():
        if subentry.subentry_type != SUBENTRY_DEVICE:
            continue
        # Deleting the subentry removes its tracker as well.
        async_add_entities(
            [IpTimeTracker(coordinator, subentry)],
            config_subentry_id=subentry.subentry_id,
        )


class IpTimeTracker(CoordinatorEntity[IpTimeCoordinator], ScannerEntity, RestoreEntity):
    """A phone that is home while any of its MAC addresses is associated.

    Phones such as iPhones use a different private MAC address on every
    Wi-Fi network (SSID), so one phone can have several addresses.
    """

    _attr_has_entity_name = True
    # Trackers are only created for devices the user picked.
    _attr_entity_registry_enabled_default = True
    # Phones are tracked on their own, without a device entry.
    _attr_device_info = DeviceInfo()

    def __init__(self, coordinator: IpTimeCoordinator, subentry: ConfigSubentry) -> None:
        """Track the phone described by a device subentry."""
        super().__init__(coordinator)
        self._subentry_id = subentry.subentry_id
        self._macs: tuple[str, ...] = tuple(subentry.data[CONF_MACS])
        # The name is stored with the device, so it does not depend on
        # whether the phone happens to be connected when the entry loads.
        self._attr_name = subentry.title
        self._attr_mac_address = self._macs[0]
        self._consider_home = timedelta(
            seconds=coordinator.config_entry.options.get(
                CONF_CONSIDER_HOME, DEFAULT_CONSIDER_HOME
            )
        )
        self._remember(self._current_station())

    @property
    @override
    def unique_id(self) -> str:
        """Identify the tracker by its subentry, as its MAC addresses may change."""
        return self._subentry_id

    @property
    def is_connected(self) -> bool | None:
        """Return True while any MAC was seen within consider_home."""
        data = self.coordinator.data
        if data is None:
            return None
        seen = self.coordinator.last_seen_any(self._macs)
        if seen is None:
            return False
        # Measured against the last successful poll, not the wall clock.
        return data.polled_at - seen <= self._consider_home

    async def async_added_to_hass(self) -> None:
        """Keep a phone home across a reload or restart for the usual grace."""
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if last_state is not None and last_state.state not in (
            STATE_NOT_HOME,
            STATE_UNAVAILABLE,
            STATE_UNKNOWN,
        ):
            self.coordinator.assume_seen(self._macs)

    @callback
    def _handle_coordinator_update(self) -> None:
        self._remember(self._current_station())
        super()._handle_coordinator_update()

    def _current_station(self) -> Station | None:
        data = self.coordinator.data
        if data is None:
            return None
        return next(
            (data.stations[mac] for mac in self._macs if mac in data.stations), None
        )

    def _remember(self, station: Station | None) -> None:
        """Keep the last seen address and name while a phone is away."""
        if station is None:
            return
        self._attr_mac_address = station.mac
        if station.ip:
            self._attr_ip_address = station.ip
        if station.hostname:
            self._attr_hostname = station.hostname
