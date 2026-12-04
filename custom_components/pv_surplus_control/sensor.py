"""Power calculations and transport diagnostics."""

from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import UnitOfPower
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import SurplusEntry
from .const import ELWA, HEAT_PUMP
from .entity import SurplusEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SurplusEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the setpoint, Modbus readback, ELWA PID and HTTPS status."""
    entities = []
    if HEAT_PUMP in entry.runtime_data.enabled:
        entities.extend((HeatPumpTarget(entry), HeatPumpRegister(entry)))
    if ELWA in entry.runtime_data.enabled:
        entities.extend((ElwaPid(entry), ElwaStatus(entry)))
    async_add_entities(entities)


class SurplusPowerSensor(SurplusEntity, SensorEntity):
    """A power sensor that reports values in watts."""

    _attr_device_class = SensorDeviceClass.POWER
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfPower.WATT


class HeatPumpTarget(SurplusPowerSensor):
    """Current calculated heat-pump setpoint, independent of transport."""

    _attr_translation_key = "wp_target"
    _attr_icon = "mdi:heat-pump"

    def __init__(self, entry: SurplusEntry) -> None:
        super().__init__(entry, HEAT_PUMP, "wp_target")

    @property
    def native_value(self) -> int | None:
        return self.coordinator.data.wp.watts

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self.coordinator.data
        attributes = {
            "modus": self.coordinator.mode,
            "status": data.wp.status,
            "quellen": list(data.wp.sources),
            "rohwert_w": data.wp.raw_watts,
            "modbus_status": data.wp_write_status,
        }
        settings = self.coordinator.priority_settings(HEAT_PUMP)
        if settings.rank:
            attributes.update(
                prioritaet=settings.rank, leistungsgrenze_w=settings.power_limit
            )
        return attributes


class HeatPumpRegister(SurplusPowerSensor):
    """Readback of the configured holding register."""

    _attr_translation_key = "wp_register"

    def __init__(self, entry: SurplusEntry) -> None:
        super().__init__(entry, HEAT_PUMP, "wp_register")
        self._attr_translation_placeholders = {
            "register": str(self.coordinator.wp_register)
        }

    @property
    def native_value(self) -> int | None:
        return self.coordinator.data.register

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "status": self.coordinator.data.register_status,
            "device_id": self.coordinator.wp_device_id,
            "register": self.coordinator.wp_register,
        }


class ElwaPid(SurplusPowerSensor):
    """Signed ELWA command derived from the grid sensor."""

    _attr_translation_key = "elwa_pid"
    _attr_icon = "mdi:water-boiler"

    def __init__(self, entry: SurplusEntry) -> None:
        super().__init__(entry, ELWA, "elwa_pid")

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.data.elwa.watts is not None

    @property
    def native_value(self) -> int | None:
        return self.coordinator.data.elwa.watts


class ElwaStatus(SurplusEntity, SensorEntity):
    """Last ELWA send result with the timestamp of the last HTTP success."""

    _attr_translation_key = "elwa_http"
    _attr_icon = "mdi:lan-connect"

    def __init__(self, entry: SurplusEntry) -> None:
        super().__init__(entry, ELWA, "elwa_http")

    @property
    def native_value(self) -> str:
        return self.coordinator.data.elwa_status

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self.coordinator.data
        attributes = {
            "letzte_http_antwort": (
                data.elwa_last_response.isoformat() if data.elwa_last_response else None
            ),
            "http_statuscode": data.elwa_http_code,
            "ziel": self.coordinator.elwa_url,
        }
        settings = self.coordinator.priority_settings(ELWA)
        if settings.rank and data.elwa_priority is not None:
            attributes.update(
                prioritaet=settings.rank,
                leistungsgrenze_w=settings.power_limit,
                sollwert_w=data.elwa_priority.watts,
                regelstatus=data.elwa_priority.status,
            )
        return attributes
