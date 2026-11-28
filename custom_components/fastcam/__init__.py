"""FastCam device setup; one consolidated status poll per minute."""
from datetime import timedelta
import asyncio
import aiohttp

from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import FastCamAPI
from .const import DOMAIN, PLATFORMS


class FastCamCoordinator(DataUpdateCoordinator):
    def __init__(self, hass, entry):
        super().__init__(hass, __import__("logging").getLogger(__name__),
                         name=entry.title, update_interval=timedelta(seconds=60))
        self.api = FastCamAPI(async_get_clientsession(hass), entry.data["host"], entry.data["token"])
        self.device_id = entry.unique_id or entry.entry_id
        self.title = entry.title

    async def _async_update_data(self):
        try:
            data = await self.api.settings()
            if data.get("id") != self.device_id:
                raise ValueError("Device identity changed")
            return data
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
            raise UpdateFailed(str(exc)) from exc


async def async_setup_entry(hass, entry):
    coordinator = FastCamCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass, entry):
    ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if ok:
        hass.data[DOMAIN].pop(entry.entry_id)
    return ok
