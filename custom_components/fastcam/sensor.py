"""Read-only performance sensors."""
from homeassistant.components.sensor import SensorEntity
from .const import DOMAIN, SENSORS
from .entity import FastCamEntity


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(FastCamSensor(coordinator, key, *meta) for key, meta in SENSORS.items())


class FastCamSensor(FastCamEntity, SensorEntity):
    def __init__(self, coordinator, key, name, unit):
        super().__init__(coordinator, key, name)
        self._attr_native_unit_of_measurement = unit

    @property
    def native_value(self):
        if self.key == "temperature" and not self.coordinator.data.get("temperature_valid"):
            return None
        return self.coordinator.data.get(self.key)
