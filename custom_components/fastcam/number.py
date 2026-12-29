"""Numeric image and stream controls."""
from homeassistant.components.number import NumberEntity, NumberMode
from .const import DOMAIN, supported_numbers
from .entity import FastCamEntity


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        FastCamNumber(coordinator, key, *meta)
        for key, meta in supported_numbers(coordinator.data).items()
    )


class FastCamNumber(FastCamEntity, NumberEntity):
    _attr_native_step = 1
    _attr_mode = NumberMode.BOX

    def __init__(self, coordinator, key, name, minimum, maximum):
        super().__init__(coordinator, key, name)
        self._attr_native_min_value = minimum
        self._attr_native_max_value = maximum

    @property
    def native_value(self):
        return self.coordinator.data.get(self.key)

    async def async_set_native_value(self, value):
        await self.set_value(value)
