"""Push relay connectivity, for the "Push relay" sensor and diagnostics."""

from __future__ import annotations

from datetime import timedelta
import logging
from typing import TYPE_CHECKING

import aiohttp

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .const import DOMAIN

if TYPE_CHECKING:
    from .data import CallbackConfigEntry

_LOGGER = logging.getLogger(__name__)

CHECK_INTERVAL = timedelta(minutes=5)
CHECK_TIMEOUT = 10


class RelayStatus(dict[str, str | None]):
    """Relay base URL -> None when reachable, else the error."""


class RelayMonitor(DataUpdateCoordinator[RelayStatus]):
    """Check the /healthz endpoint of every relay the phones use."""

    def __init__(self, hass: HomeAssistant, entry: CallbackConfigEntry) -> None:
        """Initialize."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} relays",
            update_interval=CHECK_INTERVAL,
        )
        self.checked_at: str | None = None

    @property
    def relay_urls(self) -> list[str]:
        """Relays used by registered phones."""
        assert self.config_entry is not None
        return sorted(
            {
                url
                for device in self.config_entry.runtime_data.devices
                if (url := device.relay_base_url)
            }
        )

    async def _async_update_data(self) -> RelayStatus:
        status = RelayStatus()
        if not (urls := self.relay_urls):
            self.checked_at = dt_util.utcnow().isoformat()
            return status
        session = async_get_clientsession(self.hass)
        for url in urls:
            try:
                async with session.get(
                    f"{url}/healthz",
                    timeout=aiohttp.ClientTimeout(total=CHECK_TIMEOUT),
                ) as resp:
                    status[url] = None if resp.status == 200 else f"HTTP {resp.status}"
            except (aiohttp.ClientError, TimeoutError, OSError) as err:
                status[url] = str(err) or type(err).__name__
        self.checked_at = dt_util.utcnow().isoformat()
        return status

    @property
    def connected(self) -> bool:
        """True when at least one relay is used and all of them answer."""
        return bool(self.data) and all(error is None for error in self.data.values())

    @property
    def problem(self) -> str | None:
        """Why the relay isn't connected, for display."""
        if not self.relay_urls:
            return "No phone uses a push relay"
        if not self.data:
            return "Not checked yet"
        errors = [f"{url}: {err}" for url, err in self.data.items() if err]
        return "; ".join(errors) or None
