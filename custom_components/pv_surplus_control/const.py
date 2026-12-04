"""Settings used by the PV surplus controller."""

DOMAIN = "pv_surplus_control"

CONF_GRID_SENSOR = "grid_sensor"
CONF_PV_SENSORS = "pv_sensors"
CONF_HOUSE_SENSOR = "house_sensor"
CONF_WP_HOST = "wp_host"
CONF_WP_PORT = "wp_port"
CONF_WP_DEVICE_ID = "wp_device_id"
CONF_WP_REGISTER = "wp_register"
CONF_ELWA_URL = "elwa_url"

MODE_EXPORT = "EINSPEISUNG"
MODE_WITHOUT_BATTERY = "OHNE_BATTERIE"
MODE_OFF = "AUS"
MODES = (MODE_EXPORT, MODE_WITHOUT_BATTERY, MODE_OFF)

HEAT_PUMP = "wp"
ELWA = "elwa"
DEFAULT_DEVICE_ID = 1
DEFAULT_REGISTER = 1000
REGISTER_MAX = 65535
SOURCE_MAX_AGE = 15
DEFAULT_POWER_LIMIT = 3000
ELWA_POWER_MAX = 3500


def device_identifier(entry_id: str, output: str) -> tuple[str, str]:
    """Return the stable Home Assistant identifier for a device."""
    return DOMAIN, f"{entry_id}_{output}"
