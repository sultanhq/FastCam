"""Dimmable flash with firmware-enforced maximum and timeout."""
from homeassistant.components.light import LightEntity, ColorMode, ATTR_BRIGHTNESS
from homeassistant.exceptions import HomeAssistantError
from .const import DOMAIN
from .entity import FastCamEntity


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([Flash(hass.data[DOMAIN][entry.entry_id], "led", "Flash LED")])


class Flash(FastCamEntity, LightEntity):
    _attr_supported_color_modes = {ColorMode.BRIGHTNESS}
    _attr_color_mode = ColorMode.BRIGHTNESS

    @property
    def is_on(self):
        return bool(self.coordinator.data["led"])

    @property
    def brightness(self):
        return round(255 * self.coordinator.data["led"] / max(1, self.coordinator.data["led_max"]))

    async def _set_led(self, percent):
        try:
            result = await self.coordinator.api.led(percent)
        except Exception as exc:
            raise HomeAssistantError(str(exc)) from exc
        self.coordinator.async_set_updated_data({**self.coordinator.data, "led": result["brightness"]})

    async def async_turn_on(self, **kwargs):
        maximum = self.coordinator.data["led_max"]
        await self._set_led(max(1, round(maximum * kwargs.get(ATTR_BRIGHTNESS, 255) / 255)))

    async def async_turn_off(self, **kwargs):
        await self._set_led(0)
