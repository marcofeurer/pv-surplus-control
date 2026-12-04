"""Configure the measurement sources and local device endpoints."""

import re
from collections.abc import Mapping
from ipaddress import ip_address
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_NAME, CONF_VERIFY_SSL
from homeassistant.core import callback
from homeassistant.helpers.selector import EntitySelector, EntitySelectorConfig
from yarl import URL

from .const import (
    CONF_ELWA_URL,
    CONF_GRID_SENSOR,
    CONF_HOUSE_SENSOR,
    CONF_PV_SENSORS,
    CONF_WP_DEVICE_ID,
    CONF_WP_HOST,
    CONF_WP_PORT,
    CONF_WP_REGISTER,
    DEFAULT_DEVICE_ID,
    DEFAULT_POWER_LIMIT,
    DEFAULT_REGISTER,
    DOMAIN,
    ELWA,
    ELWA_POWER_MAX,
    HEAT_PUMP,
    REGISTER_MAX,
)

_DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", re.I)


def _modbus_host(raw: str) -> str:
    host = raw.strip()
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    try:
        return str(ip_address(host))
    except ValueError:
        host = host.encode("idna").decode("ascii").lower()
    if not all(_DNS_LABEL.fullmatch(label) for label in host.rstrip(".").split(".")):
        raise ValueError("Invalid Modbus host")
    return host


def _elwa_origin(raw: str) -> str:
    raw = raw.strip()
    if "://" not in raw:
        raw = f"https://{raw}"
    url = URL(raw)
    if (
        url.scheme != "https"
        or not url.host
        or any(char.isspace() for char in raw)
        or url.user is not None
        or url.path not in ("/", "/control.html")
        or url.query_string
        or url.fragment
        or not 1 <= url.port <= 65535
    ):
        raise ValueError("Invalid ELWA address")
    _modbus_host(url.host)
    return str(url.origin())


def _endpoints(data: Mapping[str, Any]) -> set[str]:
    """Identify the writable destinations, including original paired entries."""
    endpoints = set()
    if CONF_WP_HOST in data:
        host = data[CONF_WP_HOST].rstrip(".")
        port = data[CONF_WP_PORT]
        device_id = data.get(CONF_WP_DEVICE_ID, DEFAULT_DEVICE_ID)
        register = data.get(CONF_WP_REGISTER, DEFAULT_REGISTER)
        endpoints.add(f"modbus:{host}:{port}:{device_id}:{register}")
    if CONF_ELWA_URL in data:
        url = URL(data[CONF_ELWA_URL])
        endpoint_host = (url.raw_host or "").rstrip(".")
        endpoints.add(f"elwa:{endpoint_host}:{url.port}")
    return endpoints


def _entry_title(data: Mapping[str, Any]) -> str:
    if name := data.get(CONF_NAME, "").strip():
        return name
    if CONF_WP_HOST in data:
        host = data[CONF_WP_HOST]
        port = data[CONF_WP_PORT]
        device_id = data[CONF_WP_DEVICE_ID]
        register = data[CONF_WP_REGISTER]
        return f"M-TEC {host}:{port} · {device_id}/{register}"
    return f"ELWA {data[CONF_ELWA_URL].removeprefix('https://')}"


class SurplusConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add independent Modbus or ELWA devices."""

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Configure priorities for the devices of this entry."""
        return SurplusOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose the interface for the next device."""
        return self.async_show_menu(step_id="user", menu_options=["modbus", "elwa"])

    async def async_step_modbus(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Add a M-TEC heat pump."""
        return await self._async_settings_form("modbus", user_input, modbus=True)

    async def async_step_elwa(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Add a my-PV ELWA."""
        return await self._async_settings_form("elwa", user_input, elwa=True)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Update the sensor choices, destination addresses or TLS setting."""
        entry = self._get_reconfigure_entry()
        return await self._async_settings_form(
            "reconfigure",
            user_input,
            modbus=CONF_WP_HOST in entry.data,
            elwa=CONF_ELWA_URL in entry.data,
            entry=entry,
        )

    async def _async_settings_form(
        self,
        step: str,
        user_input: dict[str, Any] | None,
        *,
        modbus: bool = False,
        elwa: bool = False,
        entry: ConfigEntry | None = None,
    ) -> ConfigFlowResult:
        errors = {}
        if user_input is not None:
            data = dict(user_input)
            for field, normalize in (
                (CONF_WP_HOST, _modbus_host),
                (CONF_ELWA_URL, _elwa_origin),
            ):
                if field not in data:
                    continue
                try:
                    data[field] = normalize(data[field])
                except ValueError:
                    errors[field] = "invalid_address"
            if not errors:
                endpoints = _endpoints(data)
                if any(
                    other is not entry and endpoints & _endpoints(other.data)
                    for other in self._async_current_entries()
                ):
                    return self.async_abort(reason="already_configured")

                unique_id = None
                if len(endpoints) == 1:
                    unique_id = next(iter(endpoints))
                    await self.async_set_unique_id(unique_id)
                if entry:
                    return self.async_update_reload_and_abort(
                        entry,
                        data=data,
                        title=entry.title if modbus and elwa else _entry_title(data),
                        unique_id=unique_id,
                    )
                return self.async_create_entry(title=_entry_title(data), data=data)

        sensor = EntitySelector(EntitySelectorConfig(domain="sensor"))
        fields: dict[Any, Any] = {}
        if not (modbus and elwa):
            fields[vol.Optional(CONF_NAME)] = str
        fields[vol.Required(CONF_GRID_SENSOR)] = sensor
        if modbus:
            fields.update(
                {
                    vol.Optional(CONF_PV_SENSORS, default=[]): EntitySelector(
                        EntitySelectorConfig(domain="sensor", multiple=True)
                    ),
                    vol.Optional(CONF_HOUSE_SENSOR): sensor,
                    vol.Required(CONF_WP_HOST): str,
                    vol.Required(CONF_WP_PORT, default=502): vol.All(
                        vol.Coerce(int), vol.Range(min=1, max=65535)
                    ),
                    vol.Required(CONF_WP_DEVICE_ID, default=DEFAULT_DEVICE_ID): vol.All(
                        vol.Coerce(int), vol.Range(min=1, max=255)
                    ),
                    vol.Required(CONF_WP_REGISTER, default=DEFAULT_REGISTER): vol.All(
                        vol.Coerce(int), vol.Range(min=0, max=REGISTER_MAX)
                    ),
                }
            )
        if elwa:
            fields.update(
                {
                    vol.Required(CONF_ELWA_URL): str,
                    vol.Required(CONF_VERIFY_SSL, default=True): bool,
                }
            )
        return self.async_show_form(
            step_id=step,
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(fields),
                user_input
                if user_input is not None
                else dict(entry.data)
                if entry
                else {},
            ),
            errors=errors,
        )


class SurplusOptionsFlow(OptionsFlow):
    """Change allocation settings while preserving live device controls."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry = self.config_entry
        fields: dict[Any, Any] = {}
        optional_sensors = []
        for output, address, max_watts in (
            (HEAT_PUMP, CONF_WP_HOST, REGISTER_MAX),
            (ELWA, CONF_ELWA_URL, ELWA_POWER_MAX),
        ):
            if address not in entry.data:
                continue
            rank = f"{output}_priority"
            limit = f"{output}_power_limit"
            ready = f"{output}_ready_sensor"
            fields[vol.Required(rank, default=0)] = vol.All(
                vol.Coerce(int), vol.Range(min=0, max=99)
            )
            fields[vol.Required(limit, default=DEFAULT_POWER_LIMIT)] = vol.All(
                vol.Coerce(int), vol.Range(min=1, max=max_watts)
            )
            fields[vol.Optional(ready)] = EntitySelector(
                EntitySelectorConfig(domain="binary_sensor")
            )
            optional_sensors.append(ready)

        if CONF_WP_HOST in entry.data:
            fields[vol.Optional("wp_power_sensor")] = EntitySelector(
                EntitySelectorConfig(domain="sensor")
            )
            optional_sensors.append("wp_power_sensor")

        errors = {}
        if user_input is not None:
            if user_input.get("wp_power_sensor") == entry.data[CONF_GRID_SENSOR]:
                errors["wp_power_sensor"] = "power_sensor_is_grid"
            else:
                options = dict(entry.options)
                for key in optional_sensors:
                    options.pop(key, None)
                options.update(user_input)
                return self.async_create_entry(data=options)

        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(fields),
                dict(entry.options) if user_input is None else user_input,
            ),
            errors=errors,
        )
