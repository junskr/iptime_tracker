"""Presence detection from the wireless client list of ipTIME routers."""

from __future__ import annotations

from functools import partial

from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant

from .api import IpTimeClient, UiMode
from .const import CONF_UI_MODE, UI_MODE_AUTO
from .coordinator import IpTimeConfigEntry, IpTimeCoordinator

PLATFORMS: list[Platform] = [Platform.DEVICE_TRACKER]


async def async_setup_entry(hass: HomeAssistant, entry: IpTimeConfigEntry) -> bool:
    """Connect to the router and start polling."""
    mode = entry.options.get(CONF_UI_MODE, UI_MODE_AUTO)
    client = await hass.async_add_executor_job(
        partial(
            IpTimeClient,
            entry.data[CONF_HOST],
            entry.data[CONF_USERNAME],
            entry.data[CONF_PASSWORD],
            ui_mode=None if mode == UI_MODE_AUTO else UiMode(mode),
        )
    )
    coordinator = IpTimeCoordinator(hass, entry, client)
    try:
        await coordinator.async_config_entry_first_refresh()
    except Exception:
        await hass.async_add_executor_job(client.close)
        raise

    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # Tracked devices are subentries; start over when they or the options
    # change.
    entry.async_on_unload(entry.add_update_listener(_async_reload_entry))
    return True


async def _async_reload_entry(hass: HomeAssistant, entry: IpTimeConfigEntry) -> None:
    """Reload after the options or the tracked devices changed."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: IpTimeConfigEntry) -> bool:
    """Stop polling and log out of the router."""
    if unload_ok := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        await hass.async_add_executor_job(entry.runtime_data.client.close)
    return unload_ok

