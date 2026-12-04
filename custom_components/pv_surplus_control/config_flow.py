"""Configure the measurement sources and local device endpoints."""

import re
from ipaddress import ip_address
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_VERIFY_SSL
from homeassistant.helpers.selector import EntitySelector, EntitySelectorConfig
from yarl import URL

from .const import (
    CONF_ELWA_URL,
    CONF_GRID_SENSOR,
    CONF_HOUSE_SENSOR,
    CONF_PV_SENSORS,
    CONF_WP_HOST,
    CONF_WP_PORT,
    DOMAIN,
    NAME,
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


class SurplusConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up one independent pair of PV surplus outputs."""

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Configure the source sensors and destination devices."""
        return self._async_settings_form("user", user_input)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Update the sensor choices, destination addresses or TLS setting."""
        return self._async_settings_form("reconfigure", user_input)

    def _async_settings_form(
        self, step: str, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        entry = self._get_reconfigure_entry() if step == "reconfigure" else None
        errors = {}
        if user_input is not None:
            data = dict(user_input)
            for field, normalize in (
                (CONF_WP_HOST, _modbus_host),
                (CONF_ELWA_URL, _elwa_origin),
            ):
                try:
                    data[field] = normalize(data[field])
                except ValueError:
                    errors[field] = "invalid_address"
            if not errors:
                if entry:
                    return self.async_update_reload_and_abort(entry, data=data)
                return self.async_create_entry(title=NAME, data=data)

        sensor = EntitySelector(EntitySelectorConfig(domain="sensor"))
        schema = vol.Schema(
            {
                vol.Required(CONF_GRID_SENSOR): sensor,
                vol.Optional(CONF_PV_SENSORS, default=[]): EntitySelector(
                    EntitySelectorConfig(domain="sensor", multiple=True)
                ),
                vol.Optional(CONF_HOUSE_SENSOR): sensor,
                vol.Required(CONF_WP_HOST): str,
                vol.Required(CONF_WP_PORT, default=502): vol.All(
                    vol.Coerce(int), vol.Range(min=1, max=65535)
                ),
                vol.Required(CONF_ELWA_URL): str,
                vol.Required(CONF_VERIFY_SSL, default=True): bool,
            }
        )
        return self.async_show_form(
            step_id=step,
            data_schema=self.add_suggested_values_to_schema(
                schema,
                user_input
                if user_input is not None
                else dict(entry.data)
                if entry
                else {},
            ),
            errors=errors,
        )
