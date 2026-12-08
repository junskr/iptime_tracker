"""Polling coordinator for ipTIME Tracker."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_SCAN_INTERVAL
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import IpTimeAuthError, IpTimeCaptchaError, IpTimeClient, IpTimeError, Station
from .const import (
    CONF_MACS,
    CONF_RSSI_THRESHOLD,
    DEFAULT_RSSI_THRESHOLD,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    RETRY_AFTER_FAILURE,
    SUBENTRY_DEVICE,
    TOLERATED_FAILURES,
)

_LOGGER = logging.getLogger(__name__)

type IpTimeConfigEntry = ConfigEntry[IpTimeCoordinator]


@dataclass(frozen=True, slots=True)
class IpTimeData:
    """Result of the latest successful poll."""

    stations: dict[str, Station]
    polled_at: datetime


class IpTimeCoordinator(DataUpdateCoordinator[IpTimeData]):
    """Poll the router and remember when each device was last seen."""

    config_entry: IpTimeConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: IpTimeConfigEntry, client: IpTimeClient
    ) -> None:
        """Set up the coordinator for one router."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(
                seconds=entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
            ),
            always_update=False,
        )
        self.client = client
        self.last_seen: dict[str, datetime] = {}
        self.consecutive_failures = 0
        self._rssi_threshold = int(
            entry.options.get(CONF_RSSI_THRESHOLD, DEFAULT_RSSI_THRESHOLD)
        )
        # Only tracked devices are remembered; other clients may rotate
        # their MAC addresses and would pile up.
        self._tracked = frozenset(
            mac
            for subentry in entry.subentries.values()
            if subentry.subentry_type == SUBENTRY_DEVICE
            for mac in subentry.data[CONF_MACS]
        )

    def last_seen_any(self, macs: Iterable[str]) -> datetime | None:
        """Return when any of the given MAC addresses was last seen."""
        return max(
            (self.last_seen[mac] for mac in macs if mac in self.last_seen),
            default=None,
        )

    def assume_seen(self, macs: Sequence[str]) -> None:
        """Count a device as seen at the latest poll unless it was seen already.

        After a reload or restart the poll times are gone. A phone that was
        home then gets the usual grace period instead of being marked away
        because it happened to be missing from the first poll.
        """
        if self.data is None or not macs or self.last_seen_any(macs) is not None:
            return
        self.last_seen[macs[0]] = self.data.polled_at

    async def _async_update_data(self) -> IpTimeData:
        try:
            stations = await self.hass.async_add_executor_job(self.client.get_stations)
        except IpTimeAuthError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key=(
                    "captcha_required"
                    if isinstance(err, IpTimeCaptchaError)
                    else "invalid_auth"
                ),
            ) from err
        except IpTimeError as err:
            self.consecutive_failures += 1
            if self.data is not None and self.consecutive_failures <= TOLERATED_FAILURES:
                # Keep the last answer for a short outage so the trackers do
                # not flap; consider_home is measured against the last poll,
                # so nobody is marked away while the router cannot be read.
                _LOGGER.debug(
                    "Router poll failed (%s of %s tolerated): %s",
                    self.consecutive_failures,
                    TOLERATED_FAILURES,
                    err,
                )
                return self.data
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed",
                translation_placeholders={"error": str(err)},
                retry_after=RETRY_AFTER_FAILURE,
            ) from err

        self.consecutive_failures = 0
        now = dt_util.utcnow()
        for mac, station in stations.items():
            if mac not in self._tracked:
                continue
            if (
                self._rssi_threshold
                and station.rssi is not None
                and station.rssi < self._rssi_threshold
            ):
                continue
            self.last_seen[mac] = now
        return IpTimeData(stations=stations, polled_at=now)
