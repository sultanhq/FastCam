"""Streaming state."""
from homeassistant.components.binary_sensor import BinarySensorEntity
from .const import DOMAIN
from .entity import FastCamEntity


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([Streaming(hass.data[DOMAIN][entry.entry_id], "streaming", "Streaming")])


class Streaming(FastCamEntity, BinarySensorEntity):
    @property
    def is_on(self):
        return bool(self.coordinator.data.get("streaming"))
