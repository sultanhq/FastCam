"""Restore the firmware profile (not a device factory reset)."""
from homeassistant.components.button import ButtonEntity
from homeassistant.helpers.entity import EntityCategory
from .const import DOMAIN
from .entity import FastCamEntity


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([Restore(hass.data[DOMAIN][entry.entry_id], "reset", "Restore camera defaults")])


class Restore(FastCamEntity, ButtonEntity):
    _attr_entity_category = EntityCategory.CONFIG

    async def async_press(self):
        await self.set_value(1)
