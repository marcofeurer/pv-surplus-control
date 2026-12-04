"""Common entity registration for the two PV surplus outputs."""

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import SurplusEntry
from .const import ELWA, device_identifier
from .controller import SurplusController


class SurplusEntity(CoordinatorEntity[SurplusController]):
    """Associate native entities with the corresponding output device."""

    _attr_has_entity_name = True

    def __init__(self, entry: SurplusEntry, output: str, key: str) -> None:
        super().__init__(entry.runtime_data)
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        default_name = "ELWA" if output == ELWA else "Wärmepumpe"
        self._attr_device_info = DeviceInfo(
            identifiers={device_identifier(entry.entry_id, output)},
            name=entry.title if entry.unique_id is not None else default_name,
            manufacturer="my-PV" if output == ELWA else "M-TEC",
        )
