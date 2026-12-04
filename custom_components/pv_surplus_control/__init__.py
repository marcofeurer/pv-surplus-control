"""Native Home Assistant integration for M-TEC and ELWA PV surplus control."""

from dataclasses import dataclass

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_VERIFY_SSL, Platform
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util.hass_dict import HassKey

from .const import CONF_ELWA_URL, CONF_WP_HOST, CONF_WP_PORT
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
