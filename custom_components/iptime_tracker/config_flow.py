"""Config flow for ipTIME Tracker."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from functools import partial
import logging
import re
from typing import Any
from urllib.parse import urlsplit

import probatio as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentry,
    ConfigSubentryData,
    ConfigSubentryFlow,
    OptionsFlow,
    SubentryFlowResult,
)
from homeassistant.const import (
    CONF_HOST,
    CONF_NAME,
    CONF_PASSWORD,
    CONF_SCAN_INTERVAL,
    CONF_USERNAME,
)
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import (
    IpTimeAuthError,
    IpTimeCaptchaError,
    IpTimeClient,
    IpTimeConnectionError,
    IpTimeError,
    Station,
    UiMode,
    base_url,
    normalize_mac,
)
from .const import (
    CONF_CONSIDER_HOME,
    CONF_MACS,
    CONF_MANUAL_MACS,
    CONF_RSSI_THRESHOLD,
    CONF_TARGETS,
    CONF_TRACKED_DEVICES,
    CONF_UI_MODE,
    CONF_YAML_MAC,
    DEFAULT_CONSIDER_HOME,
    DEFAULT_HOST,
    DEFAULT_RSSI_THRESHOLD,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_USERNAME,
    DOMAIN,
    MAX_CONSIDER_HOME,
    MAX_SCAN_INTERVAL,
    MIN_SCAN_INTERVAL,
    SUBENTRY_DEVICE,
    UI_MODE_AUTO,
)

_LOGGER = logging.getLogger(__name__)

_MAC_LIST_SPLIT = re.compile(r"[\s,;]+")

USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_HOST): TextSelector(),
        vol.Required(CONF_USERNAME): TextSelector(),
        vol.Required(CONF_PASSWORD): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD)
        ),
    }
)

REAUTH_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_USERNAME): TextSelector(),
        vol.Required(CONF_PASSWORD): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD)
        ),
    }
)


def _unique_id(host: str) -> str:
    """Identify a router by the host part of its address."""
    return (urlsplit(base_url(host)).hostname or host).lower()


def _station_label(station: Station) -> str:
    parts = (station.hostname, station.ip, station.mac, station.band)
    return " · ".join(part for part in parts if part)


def default_device_name(macs: Iterable[str], stations: Mapping[str, Station]) -> str:
    """Name a new tracker after the phone's host name and MAC address.

    Several phones report the same host name (iPhones say "iPhone"), so the
    MAC address keeps the names apart.
    """
    macs = list(macs)
    for mac in macs:
        if (station := stations.get(mac)) is not None and station.hostname:
            return f"{station.hostname} ({mac})"
    return f"ipTIME {macs[0]}"


def _device_options(
    stations: Mapping[str, Station], selected: Iterable[str]
) -> list[SelectOptionDict]:
    """List connected stations first, then selected devices that are away."""
    ordered = sorted(
        stations.values(),
        key=lambda station: (station.hostname is None, station.hostname or "", station.ip or ""),
    )
    options = [SelectOptionDict(value=st.mac, label=_station_label(st)) for st in ordered]
    options.extend(
        SelectOptionDict(value=mac, label=f"{mac} · 지금 연결 안 됨")
        for mac in selected
        if mac not in stations
    )
    return options


def _devices_schema(
    stations: Mapping[str, Station], selected: Iterable[str], field: str
) -> dict[vol.Marker, Any]:
    """Offer the connected stations under ``field`` plus a free text field."""
    fields: dict[vol.Marker, Any] = {}
    if options := _device_options(stations, selected):
        fields[vol.Optional(field)] = SelectSelector(
            SelectSelectorConfig(
                options=options, multiple=True, mode=SelectSelectorMode.LIST
            )
        )
    fields[vol.Optional(CONF_MANUAL_MACS)] = TextSelector()
    return fields


def _selected_devices(
    user_input: Mapping[str, Any], field: str
) -> tuple[list[str], list[str]]:
    """Combine picked and typed MAC addresses; also return invalid entries."""
    selected: list[str] = []
    invalid: list[str] = []
    for value in user_input.get(field, []):
        if (mac := normalize_mac(value)) is not None and mac not in selected:
            selected.append(mac)
    for token in _MAC_LIST_SPLIT.split(user_input.get(CONF_MANUAL_MACS, "").strip()):
        if not token:
            continue
        if (mac := normalize_mac(token)) is None:
            invalid.append(token)
        elif mac not in selected:
            selected.append(mac)
    return selected, invalid


def _device_macs(entry: ConfigEntry, *, exclude: str | None = None) -> set[str]:
    """Return the MAC addresses of the tracked devices, except one of them."""
    return {
        mac
        for subentry in entry.subentries.values()
        if subentry.subentry_type == SUBENTRY_DEVICE and subentry.subentry_id != exclude
        for mac in subentry.data[CONF_MACS]
    }


def _latest_stations(entry: ConfigEntry) -> dict[str, Station]:
    """Return the stations of the latest poll while the entry is running."""
    coordinator = getattr(entry, "runtime_data", None)
    if coordinator is None or coordinator.data is None:
        return {}
    return coordinator.data.stations


def _imported_devices(targets: Iterable[Mapping[str, Any]]) -> dict[str, list[str]]:
    """Turn the targets of a version 1.x YAML configuration into tracked devices.

    Targets that share a name become one device with several MAC addresses,
    such as a phone listed once per Wi-Fi network.
    """
    devices: dict[str, list[str]] = {}
    seen: set[str] = set()
    for target in targets:
        if (mac := normalize_mac(target[CONF_YAML_MAC])) is None:
            _LOGGER.warning(
                "Skipping %s from the YAML configuration: %s is not a MAC address",
                target[CONF_NAME],
                target[CONF_YAML_MAC],
            )
            continue
        if mac in seen:
            _LOGGER.warning(
                "Skipping %s for %s from the YAML configuration: listed twice",
                mac,
                target[CONF_NAME],
            )
            continue
        seen.add(mac)
        name = str(target[CONF_NAME]).strip() or f"ipTIME {mac}"
        devices.setdefault(name, []).append(mac)
    return devices


async def _async_read_stations(
    flow: ConfigFlow, host: str, username: str, password: str
) -> tuple[dict[str, str], dict[str, Station]]:
    """Log in once and return form errors plus the current stations."""
    client = await flow.hass.async_add_executor_job(
        partial(IpTimeClient, host, username, password)
    )
    try:
        stations = await flow.hass.async_add_executor_job(client.get_stations)
    except IpTimeCaptchaError:
        return {"base": "captcha_required"}, {}
    except IpTimeAuthError:
        return {"base": "invalid_auth"}, {}
    except IpTimeConnectionError:
        return {"base": "cannot_connect"}, {}
    except IpTimeError as err:
        _LOGGER.warning(
            "Unexpected answer from the router at %s: %s (%s)",
            host,
            err,
            client.last_problem,
        )
        return {"base": "unsupported_response"}, {}
    except Exception:
        _LOGGER.exception("Unexpected error while contacting the router at %s", host)
        return {"base": "unknown"}, {}
    finally:
        await flow.hass.async_add_executor_job(client.close)
    return {}, stations


class IpTimeTrackerConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up a router and choose the devices to track."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the flow."""
        self._entry_data: dict[str, Any] = {}
        self._stations: dict[str, Station] = {}

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> IpTimeTrackerOptionsFlow:
        """Return the options flow."""
        return IpTimeTrackerOptionsFlow()

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Each tracked phone is a subentry of the router entry."""
        return {SUBENTRY_DEVICE: TrackedDeviceFlow}

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the router address and admin account."""
        errors: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            try:
                unique_id = _unique_id(host)
            except ValueError:
                errors[CONF_HOST] = "invalid_host"
            else:
                await self.async_set_unique_id(unique_id)
                self._abort_if_unique_id_configured()
                errors, stations = await _async_read_stations(
                    self, host, user_input[CONF_USERNAME], user_input[CONF_PASSWORD]
                )
                if not errors:
                    self._entry_data = {
                        CONF_HOST: host,
                        CONF_USERNAME: user_input[CONF_USERNAME],
                        CONF_PASSWORD: user_input[CONF_PASSWORD],
                    }
                    self._stations = stations
                    return await self.async_step_devices()

        suggested = {CONF_HOST: DEFAULT_HOST, CONF_USERNAME: DEFAULT_USERNAME}
        if user_input is not None:
            suggested = {
                CONF_HOST: user_input[CONF_HOST],
                CONF_USERNAME: user_input[CONF_USERNAME],
            }
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(USER_SCHEMA, suggested),
            errors=errors,
        )

    async def async_step_devices(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick the devices whose presence should be tracked."""
        errors: dict[str, str] = {}
        if user_input is not None:
            tracked, invalid = _selected_devices(user_input, CONF_TRACKED_DEVICES)
            if invalid:
                errors[CONF_MANUAL_MACS] = "invalid_mac"
            elif not tracked:
                errors["base"] = "no_devices"
            else:
                return self.async_create_entry(
                    title=f"ipTIME {self._entry_data[CONF_HOST]}",
                    data=self._entry_data,
                    options={
                        CONF_SCAN_INTERVAL: DEFAULT_SCAN_INTERVAL,
                        CONF_CONSIDER_HOME: DEFAULT_CONSIDER_HOME,
                        CONF_RSSI_THRESHOLD: DEFAULT_RSSI_THRESHOLD,
                        CONF_UI_MODE: UI_MODE_AUTO,
                    },
                    # One tracker per picked device; MACs a phone uses on
                    # other networks are added to it later.
                    subentries=[
                        ConfigSubentryData(
                            subentry_type=SUBENTRY_DEVICE,
                            title=default_device_name([mac], self._stations),
                            data={CONF_MACS: [mac]},
                            unique_id=None,
                        )
                        for mac in tracked
                    ],
                )

        schema = vol.Schema(_devices_schema(self._stations, [], CONF_TRACKED_DEVICES))
        if user_input is not None:
            schema = self.add_suggested_values_to_schema(schema, user_input)
        return self.async_show_form(
            step_id="devices",
            data_schema=schema,
            errors=errors,
            description_placeholders={"count": str(len(self._stations))},
        )

    async def async_step_import(self, import_data: dict[str, Any]) -> ConfigFlowResult:
        """Import the YAML configuration of version 1.x once."""
        # Written like the address field of the form: http:// is the default.
        host = import_data[CONF_HOST].strip().rstrip("/").removeprefix("http://")
        try:
            unique_id = _unique_id(host)
        except ValueError:
            return self.async_abort(reason="invalid_host")
        await self.async_set_unique_id(unique_id)
        self._abort_if_unique_id_configured()

        errors, _stations = await _async_read_stations(
            self, host, import_data[CONF_USERNAME], import_data[CONF_PASSWORD]
        )
        if errors:
            return self.async_abort(reason=errors["base"])
        if not (devices := _imported_devices(import_data[CONF_TARGETS])):
            return self.async_abort(reason="no_devices")

        scan_interval = min(
            max(int(import_data[CONF_SCAN_INTERVAL]), MIN_SCAN_INTERVAL), MAX_SCAN_INTERVAL
        )
        return self.async_create_entry(
            title=f"ipTIME {host}",
            data={
                CONF_HOST: host,
                CONF_USERNAME: import_data[CONF_USERNAME],
                CONF_PASSWORD: import_data[CONF_PASSWORD],
            },
            options={
                CONF_SCAN_INTERVAL: scan_interval,
                # Version 1.x marked a phone away at the second poll it was
                # missing from, whatever the interval.
                CONF_CONSIDER_HOME: scan_interval,
                CONF_RSSI_THRESHOLD: DEFAULT_RSSI_THRESHOLD,
                CONF_UI_MODE: UI_MODE_AUTO,
            },
            subentries=[
                ConfigSubentryData(
                    subentry_type=SUBENTRY_DEVICE,
                    title=name,
                    data={CONF_MACS: macs},
                    unique_id=None,
                )
                for name, macs in devices.items()
            ],
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Start re-authentication after the router rejected the account."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the admin account again."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            errors, _stations = await _async_read_stations(
                self,
                entry.data[CONF_HOST],
                user_input[CONF_USERNAME],
                user_input[CONF_PASSWORD],
            )
            if not errors:
                updates = {
                    CONF_USERNAME: user_input[CONF_USERNAME],
                    CONF_PASSWORD: user_input[CONF_PASSWORD],
                }
                if entry.update_listeners:
                    # A running entry is reloaded by its update listener.
                    return self.async_update_and_abort(entry, data_updates=updates)
                return self.async_update_reload_and_abort(entry, data_updates=updates)

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=self.add_suggested_values_to_schema(
                REAUTH_SCHEMA, {CONF_USERNAME: entry.data[CONF_USERNAME]}
            ),
            errors=errors,
            description_placeholders={"host": entry.data[CONF_HOST]},
        )


class TrackedDeviceFlow(ConfigSubentryFlow):
    """Add a phone to track, or change its name and MAC addresses."""

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Add a tracked device."""
        return await self._async_step_device("user", None, user_input)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Change the name or MAC addresses of a tracked device."""
        return await self._async_step_device(
            "reconfigure", self._get_reconfigure_subentry(), user_input
        )

    async def _async_step_device(
        self,
        step_id: str,
        subentry: ConfigSubentry | None,
        user_input: dict[str, Any] | None,
    ) -> SubentryFlowResult:
        entry = self._get_entry()
        stations = _latest_stations(entry)
        # A MAC address belongs to one tracked device only.
        taken = _device_macs(entry, exclude=subentry.subentry_id if subentry else None)
        errors: dict[str, str] = {}
        if user_input is not None:
            macs, invalid = _selected_devices(user_input, CONF_MACS)
            if invalid:
                errors[CONF_MANUAL_MACS] = "invalid_mac"
            elif not macs:
                errors["base"] = "no_devices"
            elif any(mac in taken for mac in macs):
                errors["base"] = "mac_in_use"
            else:
                name = str(user_input.get(CONF_NAME) or "").strip()
                title = name or default_device_name(macs, stations)
                data = {CONF_MACS: macs}
                if subentry is None:
                    return self.async_create_entry(title=title, data=data)
                # The entry's update listener reloads the trackers.
                return self.async_update_and_abort(entry, subentry, title=title, data=data)

        current = list(subentry.data[CONF_MACS]) if subentry else []
        free = {mac: station for mac, station in stations.items() if mac not in taken}
        schema = vol.Schema(
            {
                vol.Optional(CONF_NAME): TextSelector(),
                **_devices_schema(free, current, CONF_MACS),
            }
        )
        suggested: Mapping[str, Any] = (
            {CONF_NAME: subentry.title, CONF_MACS: current} if subentry else {}
        )
        if user_input is not None:
            suggested = user_input
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(schema, suggested),
            errors=errors,
        )


class IpTimeTrackerOptionsFlow(OptionsFlow):
    """Change polling and presence timing; the entry reloads afterwards."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the options form."""
        if user_input is not None:
            return self.async_create_entry(
                data={
                    CONF_SCAN_INTERVAL: int(user_input[CONF_SCAN_INTERVAL]),
                    CONF_CONSIDER_HOME: int(user_input[CONF_CONSIDER_HOME]),
                    CONF_RSSI_THRESHOLD: int(user_input[CONF_RSSI_THRESHOLD]),
                    CONF_UI_MODE: user_input[CONF_UI_MODE],
                }
            )

        options = self.config_entry.options
        fields: dict[vol.Marker, Any] = {
            vol.Required(
                CONF_SCAN_INTERVAL,
                default=options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
            ): NumberSelector(
                NumberSelectorConfig(
                    min=MIN_SCAN_INTERVAL,
                    max=MAX_SCAN_INTERVAL,
                    step=1,
                    mode=NumberSelectorMode.BOX,
                    unit_of_measurement="s",
                )
            ),
            vol.Required(
                CONF_CONSIDER_HOME,
                default=options.get(CONF_CONSIDER_HOME, DEFAULT_CONSIDER_HOME),
            ): NumberSelector(
                NumberSelectorConfig(
                    min=0,
                    max=MAX_CONSIDER_HOME,
                    step=1,
                    mode=NumberSelectorMode.BOX,
                    unit_of_measurement="s",
                )
            ),
            vol.Required(
                CONF_RSSI_THRESHOLD,
                default=options.get(CONF_RSSI_THRESHOLD, DEFAULT_RSSI_THRESHOLD),
            ): NumberSelector(
                NumberSelectorConfig(
                    min=-100,
                    max=0,
                    step=1,
                    mode=NumberSelectorMode.BOX,
                    unit_of_measurement="dBm",
                )
            ),
            vol.Required(
                CONF_UI_MODE, default=options.get(CONF_UI_MODE, UI_MODE_AUTO)
            ): SelectSelector(
                SelectSelectorConfig(
                    options=[UI_MODE_AUTO, *(mode.value for mode in UiMode)],
                    translation_key=CONF_UI_MODE,
                    mode=SelectSelectorMode.DROPDOWN,
                )
            ),
        }
        return self.async_show_form(step_id="init", data_schema=vol.Schema(fields))
