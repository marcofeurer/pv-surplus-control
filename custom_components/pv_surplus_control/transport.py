"""Local Modbus-TCP transport for the WP and HTTPS transport for ELWA."""

from asyncio import timeout

from aiohttp import ClientError, ClientSession, ClientTimeout
from pymodbus.client import AsyncModbusTcpClient
from pymodbus.exceptions import ModbusException

from .const import DEVICE_ID, REGISTER_MAX, WP_REGISTER


class TransportError(Exception):
    """A device did not complete the requested operation."""


class HeatPumpClient:
    """Read and write the fixed M-TEC holding register."""

    def __init__(self, host: str, port: int) -> None:
        self._client = AsyncModbusTcpClient(
            port=port, host=host, timeout=2, retries=0, reconnect_delay=0
        )

    async def async_write(self, watts: int) -> None:
        """Write one uint16 holding register with function code 6."""
        if not 0 <= watts <= REGISTER_MAX:
            raise ValueError("WP setpoint must be an unsigned 16-bit integer")
        try:
            async with timeout(2):
                await self._async_connect()
                response = await self._client.write_register(
                    WP_REGISTER, watts, device_id=DEVICE_ID
                )
        except (ModbusException, OSError, TimeoutError) as err:
            self.close()
            raise TransportError("Modbus-Schreibzugriff fehlgeschlagen") from err
        if response.isError():
            raise TransportError(
                f"Modbus-Schreibfehler {getattr(response, 'exception_code', '?')}"
            )

    async def async_read(self) -> int:
        """Read back the current holding register with function code 3."""
        try:
            async with timeout(2):
                await self._async_connect()
                response = await self._client.read_holding_registers(
                    WP_REGISTER, count=1, device_id=DEVICE_ID
                )
        except (ModbusException, OSError, TimeoutError) as err:
            self.close()
            raise TransportError("Modbus-Lesezugriff fehlgeschlagen") from err
        if response.isError():
            raise TransportError(
                f"Modbus-Lesefehler {getattr(response, 'exception_code', '?')}"
            )
        if len(response.registers) != 1:
            raise TransportError("Modbus-Antwort enthält keinen Registerwert")
        return response.registers[0]

    async def _async_connect(self) -> None:
        if not self._client.connected and not await self._client.connect():
            self.close()
            raise TransportError("Keine Modbus-Verbindung zur Wärmepumpe")

    def close(self) -> None:
        """Close the TCP connection and cancel reconnect attempts."""
        self._client.close()


class ElwaClient:
    """Send the signed grid power to the configured ELWA endpoint."""

    def __init__(self, session: ClientSession, url: str, *, verify_ssl: bool) -> None:
        self._session = session
        self.url = f"{url}/control.html"
        self._verify_ssl = verify_ssl

    async def async_send(self, watts: int) -> int:
        """Return the HTTPS status reported by the ELWA."""
        try:
            async with self._session.get(
                self.url,
                params={"pid_power": str(watts)},
                ssl=self._verify_ssl,
                allow_redirects=False,
                timeout=ClientTimeout(total=4),
            ) as response:
                return response.status
        except (ClientError, TimeoutError) as err:
            raise TransportError("Keine HTTPS-Antwort der ELWA") from err
