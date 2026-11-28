"""Common device registry and settings handling."""
import asyncio
import aiohttp

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.helpers.device_registry import DeviceInfo

from .const import DOMAIN


class FastCamEntity(CoordinatorEntity):
    _attr_has_entity_name = True

    def __init__(self, coordinator, key, name):
        super().__init__(coordinator)
        self.key = key
        self._attr_name = name
        self._attr_unique_id = f"{coordinator.device_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.device_id)},
            name=coordinator.title, manufacturer="FastCam", model="ESP32-CAM / OV2640",
            configuration_url=str(coordinator.api.base),
            sw_version=coordinator.data.get("firmware"),
        )

    async def set_value(self, value):
        try:
            data = await self.coordinator.api.set(self.key, value)
        except (aiohttp.ClientError, asyncio.TimeoutError, RuntimeError, ValueError) as exc:
            raise HomeAssistantError(str(exc)) from exc
        self.coordinator.async_set_updated_data(data)
