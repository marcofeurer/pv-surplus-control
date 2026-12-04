"""Native mode selector for heat-pump surplus control."""

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import SurplusEntry
from .const import HEAT_PUMP, MODES
from .entity import SurplusEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SurplusEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the three supported heat-pump operating modes."""
    async_add_entities([HeatPumpMode(entry)])


class HeatPumpMode(SurplusEntity, SelectEntity):
    """Select the source of the heat-pump setpoint or explicitly send zero."""

    _attr_translation_key = "wp_mode"
    _attr_icon = "mdi:solar-power"
    _attr_options = list(MODES)

    def __init__(self, entry: SurplusEntry) -> None:
        super().__init__(entry, HEAT_PUMP, "wp_mode")

    @property
    def current_option(self) -> str:
        return self.coordinator.mode

    async def async_select_option(self, option: str) -> None:
        """Persist the new mode and update the calculated setpoint."""
        self.coordinator.async_set_mode(option)
