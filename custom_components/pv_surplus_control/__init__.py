"""Native Home Assistant integration for M-TEC and ELWA PV surplus control."""

from asyncio import Lock
from dataclasses import dataclass

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import CONF_VERIFY_SSL, Platform
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import DeviceEntry
from homeassistant.util.hass_dict import HassKey

from .const import (
    CONF_ELWA_URL,
    CONF_HOUSE_SENSOR,
    CONF_PV_SENSORS,
    CONF_WP_DEVICE_ID,
    CONF_WP_HOST,
    CONF_WP_PORT,
    CONF_WP_REGISTER,
    ELWA,
    HEAT_PUMP,
    device_identifier,
)
from .controller import SurplusController
from .scheduler import SurplusScheduler
from .transport import ElwaClient, HeatPumpClient

type SurplusEntry = ConfigEntry[SurplusController]


@dataclass(slots=True)
class _SharedModbus:
    client: HeatPumpClient
    users: int = 0


_MODBUS_GATEWAYS: HassKey[dict[tuple[str, int], _SharedModbus]] = HassKey(
    "pv_surplus_control_modbus_gateways"
)
_SCHEDULER: HassKey[SurplusScheduler] = HassKey("pv_surplus_control_scheduler")
_DEVICE_REMOVAL_LOCK: HassKey[Lock] = HassKey("pv_surplus_control_device_removal_lock")
_CONNECTION_KEYS = {HEAT_PUMP: CONF_WP_HOST, ELWA: CONF_ELWA_URL}
_DEVICE_FIELDS = {
    HEAT_PUMP: {
        CONF_WP_HOST,
        CONF_WP_PORT,
        CONF_WP_DEVICE_ID,
        CONF_WP_REGISTER,
        CONF_PV_SENSORS,
        CONF_HOUSE_SENSOR,
    },
    ELWA: {CONF_ELWA_URL, CONF_VERIFY_SSL},
}


@callback
def _acquire_modbus(
    hass: HomeAssistant, host: str, port: int
) -> tuple[HeatPumpClient, CALLBACK_TYPE]:
    gateways = hass.data.setdefault(_MODBUS_GATEWAYS, {})
    address = (host.rstrip("."), port)
    if (gateway := gateways.get(address)) is None:
        gateway = gateways[address] = _SharedModbus(HeatPumpClient(host, port))
    gateway.users += 1

    @callback
    def release() -> None:
        gateway.users -= 1
        if gateway.users == 0:
            gateway.client.close()
            del gateways[address]

    return gateway.client, release


def _platforms(entry: SurplusEntry) -> tuple[Platform, ...]:
    platforms = (Platform.SENSOR, Platform.SWITCH)
    if CONF_WP_HOST in entry.data:
        return (*platforms, Platform.SELECT)
    return platforms


async def async_setup_entry(hass: HomeAssistant, entry: SurplusEntry) -> bool:
    """Restore settings and start the configured devices."""
    elwa = (
        ElwaClient(
            async_get_clientsession(hass),
            entry.data[CONF_ELWA_URL],
            verify_ssl=entry.data[CONF_VERIFY_SSL],
        )
        if CONF_ELWA_URL in entry.data
        else None
    )
    wp, release_wp = (
        _acquire_modbus(hass, entry.data[CONF_WP_HOST], entry.data[CONF_WP_PORT])
        if CONF_WP_HOST in entry.data
        else (None, None)
    )
    controller = entry.runtime_data = SurplusController(
        hass, entry, wp, elwa, release_wp
    )
    try:
        await hass.config_entries.async_forward_entry_setups(entry, _platforms(entry))
    except BaseException:
        await controller.async_stop()
        raise
    if (scheduler := hass.data.get(_SCHEDULER)) is None:
        scheduler = hass.data[_SCHEDULER] = SurplusScheduler(hass)
    controller.async_start(scheduler.async_add(controller))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: SurplusEntry) -> bool:
    """Unload entities and stop writing to the configured devices."""
    if not await hass.config_entries.async_unload_platforms(entry, _platforms(entry)):
        return False
    await entry.runtime_data.async_stop()
    return True


async def async_remove_entry(hass: HomeAssistant, entry: SurplusEntry) -> None:
    """Stop device requests even if a platform refused to unload."""
    if (controller := getattr(entry, "runtime_data", None)) is not None:
        await controller.async_stop()


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: SurplusEntry, device: DeviceEntry
) -> bool:
    """Remove the selected output and let Home Assistant clean its registry."""
    async with hass.data.setdefault(_DEVICE_REMOVAL_LOCK, Lock()):
        async with entry.setup_lock:
            if hass.config_entries.async_get_entry(entry.entry_id) is not entry:
                return False
            outputs = {
                output for output, key in _CONNECTION_KEYS.items() if key in entry.data
            }
            selected = {
                output
                for output in outputs
                if device_identifier(entry.entry_id, output) in device.identifiers
            }
            if len(selected) != 1:
                return False
            if len(outputs) > 1:
                return await _async_remove_paired_output(hass, entry, selected.pop())

        # The manager needs the entry lock itself to remove the config entry.
        await hass.config_entries.async_remove(entry.entry_id)
        return True


async def _async_remove_paired_output(
    hass: HomeAssistant, entry: SurplusEntry, output: str
) -> bool:
    """Keep the remaining output in its existing config entry."""
    reload_entry = entry.state in (
        ConfigEntryState.LOADED,
        ConfigEntryState.SETUP_RETRY,
    )
    if not entry.state.recoverable or not await entry.async_unload(hass):
        return False

    data = {
        key: value
        for key, value in entry.data.items()
        if key not in _DEVICE_FIELDS[output]
    }
    options = {
        key: value
        for key, value in entry.options.items()
        if key != output and not key.startswith(f"{output}_")
    }
    if output == HEAT_PUMP:
        options.pop("mode", None)
    hass.config_entries.async_update_entry(entry, data=data, options=options)
    if reload_entry:
        await entry.async_setup(hass)
    return True
