"""Resolution, clock and white-balance controls."""
from homeassistant.components.select import SelectEntity
from .const import DOMAIN, SELECTS
from .entity import FastCamEntity


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(FastCamSelect(coordinator, key, *meta) for key, meta in SELECTS.items())


class FastCamSelect(FastCamEntity, SelectEntity):
    def __init__(self, coordinator, key, name, mapping):
        super().__init__(coordinator, key, name)
        self.mapping = mapping
        self._attr_options = list(mapping.values())

    @property
    def current_option(self):
        return self.mapping.get(self.coordinator.data.get(self.key))

    async def async_select_option(self, option):
        await self.set_value(next(k for k, v in self.mapping.items() if v == option))
