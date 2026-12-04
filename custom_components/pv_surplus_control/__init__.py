"""Native Home Assistant integration for M-TEC and ELWA PV surplus control."""

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_VERIFY_SSL, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import CONF_ELWA_URL, CONF_WP_HOST, CONF_WP_PORT
from .controller import SurplusController
from .transport import ElwaClient, HeatPumpClient

type SurplusEntry = ConfigEntry[SurplusController]

_PLATFORMS = (Platform.SENSOR, Platform.SELECT, Platform.SWITCH)


async def async_setup_entry(hass: HomeAssistant, entry: SurplusEntry) -> bool:
    """Restore settings and start both device schedules."""
    wp = HeatPumpClient(entry.data[CONF_WP_HOST], entry.data[CONF_WP_PORT])
    elwa = ElwaClient(
        async_get_clientsession(hass),
        entry.data[CONF_ELWA_URL],
        verify_ssl=entry.data[CONF_VERIFY_SSL],
    )
    controller = entry.runtime_data = SurplusController(hass, entry, wp, elwa)
    try:
        await hass.config_entries.async_forward_entry_setups(entry, _PLATFORMS)
    except BaseException:
        await controller.async_stop()
        raise
    controller.async_start()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: SurplusEntry) -> bool:
    """Unload entities and stop writing to the configured devices."""
    if not await hass.config_entries.async_unload_platforms(entry, _PLATFORMS):
        return False
    await entry.runtime_data.async_stop()
    return True
