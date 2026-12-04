"""Separate native write-enable switches for Modbus and HTTPS."""

from typing import Any

from homeassistant.components.switch import SwitchEntity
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
    """Add two independent write-enable switches."""
    async_add_entities([OutputSwitch(entry, HEAT_PUMP), OutputSwitch(entry, ELWA)])


class OutputSwitch(SurplusEntity, SwitchEntity):
    """Allow or suspend writing on a single output."""

    _attr_icon = "mdi:transit-connection-variant"

    def __init__(self, entry: SurplusEntry, output: str) -> None:
        key = f"{output}_output"
        super().__init__(entry, output, key)
        self._output = output
        self._attr_translation_key = key

    @property
    def is_on(self) -> bool:
        return self.coordinator.enabled[self._output]

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Allow writes from the next regulation cycle."""
        self.coordinator.async_set_enabled(self._output, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Suspend further writes for this device."""
        self.coordinator.async_set_enabled(self._output, False)
