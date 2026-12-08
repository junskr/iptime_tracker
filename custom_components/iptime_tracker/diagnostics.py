"""Diagnostics for ipTIME Tracker."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant

from .const import CONF_MACS, SUBENTRY_DEVICE
from .coordinator import IpTimeConfigEntry

TO_REDACT = {CONF_PASSWORD, CONF_USERNAME}


def _mask(mac: str) -> str:
    """Keep only the vendor part of a MAC address the user does not track."""
    return f"{mac[:8]}:xx:xx:xx"


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: IpTimeConfigEntry
) -> dict[str, Any]:
    """Return what is needed to debug the router connection."""
    coordinator = entry.runtime_data
    client = coordinator.client
    devices = [
        {"name": subentry.title, "macs": list(subentry.data[CONF_MACS])}
        for subentry in entry.subentries.values()
        if subentry.subentry_type == SUBENTRY_DEVICE
    ]
    tracked = {mac for device in devices for mac in device["macs"]}
    data = coordinator.data

    stations: list[dict[str, Any]] = []
    if data is not None:
        for mac, station in sorted(data.stations.items()):
            is_tracked = mac in tracked
            stations.append(
                {
                    "mac": mac if is_tracked else _mask(mac),
                    "tracked": is_tracked,
                    "ip": station.ip if is_tracked else None,
                    "hostname": station.hostname if is_tracked else None,
                    "band": station.band,
                    "rssi": station.rssi,
                    "mesh": station.mesh,
                }
            )

    return {
        "entry": {
            "version": entry.version,
            "data": async_redact_data(dict(entry.data), TO_REDACT),
            "options": dict(entry.options),
        },
        "devices": devices,
        "router": {
            "ui_mode": client.ui_mode,
            "model": client.model,
            "mesh_enabled": client.mesh_enabled,
            "last_problem": client.last_problem,
        },
        "polling": {
            "last_update_success": coordinator.last_update_success,
            "consecutive_failures": coordinator.consecutive_failures,
            "polled_at": data.polled_at.isoformat() if data else None,
            "last_seen": {
                mac: seen.isoformat()
                for mac, seen in coordinator.last_seen.items()
                if mac in tracked
            },
        },
        "stations": stations,
    }
