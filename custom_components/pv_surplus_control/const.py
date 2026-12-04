"""Settings used by the PV surplus controller."""

DOMAIN = "pv_surplus_control"
NAME = "PV-Überschussregelung"

CONF_GRID_SENSOR = "grid_sensor"
CONF_PV_SENSORS = "pv_sensors"
CONF_HOUSE_SENSOR = "house_sensor"
CONF_WP_HOST = "wp_host"
CONF_WP_PORT = "wp_port"
CONF_ELWA_URL = "elwa_url"

MODE_EXPORT = "EINSPEISUNG"
MODE_WITHOUT_BATTERY = "OHNE_BATTERIE"
MODE_OFF = "AUS"
MODES = (MODE_EXPORT, MODE_WITHOUT_BATTERY, MODE_OFF)

HEAT_PUMP = "wp"
ELWA = "elwa"
DEVICE_ID = 1
WP_REGISTER = 1000
REGISTER_MAX = 65535
SOURCE_MAX_AGE = 15
