"""Local Modbus-TCP transport for the WP and HTTPS transport for ELWA."""

from asyncio import CancelledError, Lock, timeout
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from math import isfinite

from aiohttp import ClientError, ClientSession, ClientTimeout
from pymodbus.client import AsyncModbusTcpClient
from pymodbus.exceptions import ModbusException

from .const import DEFAULT_DEVICE_ID, DEFAULT_REGISTER, REGISTER_MAX


class TransportError(Exception):
    """A device did not complete the requested operation."""


class HeatPumpClient:
    """Serialize M-TEC register operations on one Modbus TCP endpoint."""

    def __init__(self, host: str, port: int) -> None:
        self._client = AsyncModbusTcpClient(
            port=port, host=host, timeout=2, retries=0, reconnect_delay=0
        )
        self._lock = Lock()

    async def async_write(
        self,
        watts: int,
        *,
        device_id: int = DEFAULT_DEVICE_ID,
        register: int = DEFAULT_REGISTER,
    ) -> None:
        """Write one uint16 holding register with function code 6."""
        if not 0 <= watts <= REGISTER_MAX:
            raise ValueError("WP setpoint must be an unsigned 16-bit integer")
        try:
            async with self._async_connection() as client:
                response = await client.write_register(
                    register, watts, device_id=device_id
                )
        except (ModbusException, OSError, TimeoutError) as err:
            raise TransportError("Modbus-Schreibzugriff fehlgeschlagen") from err
        if response.isError():
            raise TransportError(
                f"Modbus-Schreibfehler {getattr(response, 'exception_code', '?')}"
            )

    async def async_read(
        self, *, device_id: int = DEFAULT_DEVICE_ID, register: int = DEFAULT_REGISTER
    ) -> int:
        """Read back the current holding register with function code 3."""
        try:
            async with self._async_connection() as client:
                response = await client.read_holding_registers(
                    register, count=1, device_id=device_id
                )
        except (ModbusException, OSError, TimeoutError) as err:
            raise TransportError("Modbus-Lesezugriff fehlgeschlagen") from err
        if response.isError():
            raise TransportError(
                f"Modbus-Lesefehler {getattr(response, 'exception_code', '?')}"
            )
        if len(response.registers) != 1:
            raise TransportError("Modbus-Antwort enthält keinen Registerwert")
        return response.registers[0]

    @asynccontextmanager
    async def _async_connection(self) -> AsyncIterator[AsyncModbusTcpClient]:
        async with timeout(2), self._lock:
            try:
                if not self._client.connected and not await self._client.connect():
                    raise TransportError("Keine Modbus-Verbindung zur Wärmepumpe")
                yield self._client
            except (
                CancelledError,
                ModbusException,
                OSError,
                TimeoutError,
                TransportError,
            ):
                self.close()
                raise

    def close(self) -> None:
        """Close the TCP connection and cancel reconnect attempts."""
        self._client.close()


class ElwaClient:
    """Send the signed grid power to the configured ELWA endpoint."""

    def __init__(self, session: ClientSession, url: str, *, verify_ssl: bool) -> None:
        self._session = session
        self.url = f"{url}/control.html"
        self._status_url = f"{url}/data.jsn"
        self._verify_ssl = verify_ssl

    async def async_send(self, watts: int, *, absolute: bool = False) -> int:
        """Return the HTTPS status reported by the ELWA."""
        parameter = "power" if absolute else "pid_power"
        try:
            async with self._session.get(
                self.url,
                params={parameter: str(watts)},
                ssl=self._verify_ssl,
                allow_redirects=False,
                timeout=ClientTimeout(total=4),
            ) as response:
                return response.status
        except (ClientError, TimeoutError) as err:
            raise TransportError("Keine HTTPS-Antwort der ELWA") from err

    async def async_read_power(self) -> float:
        """Read actual heating power from the ELWA's local status endpoint."""
        try:
            async with self._session.get(
                self._status_url,
                ssl=self._verify_ssl,
                allow_redirects=False,
                timeout=ClientTimeout(total=2),
            ) as response:
                response.raise_for_status()
                data = await response.json(content_type=None)
            if not isinstance(data, dict):
                raise ValueError("Expected a JSON object")
            value = data.get("power_elwa2", data.get("power"))
            if isinstance(value, bool):
                raise ValueError("Expected power in watts")
            power = float(value)
        except (ClientError, TimeoutError, TypeError, ValueError, OverflowError) as err:
            raise TransportError("ELWA-Istleistung fehlt") from err
        if not isfinite(power) or power < 0:
            raise TransportError("ELWA-Istleistung ungültig")
        return power
