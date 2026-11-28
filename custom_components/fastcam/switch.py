"""Boolean image settings."""
from homeassistant.components.switch import SwitchEntity
from .const import DOMAIN, SWITCHES
from .entity import FastCamEntity


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(FastCamSwitch(coordinator, key, name) for key, name in SWITCHES.items())


class FastCamSwitch(FastCamEntity, SwitchEntity):
    @property
    def is_on(self):
        return bool(self.coordinator.data.get(self.key))

    async def async_turn_on(self, **kwargs):
        await self.set_value(1)

    async def async_turn_off(self, **kwargs):
        await self.set_value(0)
