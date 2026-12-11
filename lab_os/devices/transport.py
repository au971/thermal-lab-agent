"""Transport layer: the bytes-level connection under a device driver.

A transport knows how to talk to an address (serial port, VISA resource, TCP
socket) and nothing about what the instrument means.  Drivers issue read-only
identification queries through a transport; adapters expose capabilities.

Hardware libraries are imported lazily so importing this module never opens a
port.  Every transport is usable with hardware absent: open() raises, callers
catch and report unreachable.
"""
from __future__ import annotations

import re
import socket
from abc import ABC, abstractmethod
from typing import Optional

MAX_IDENTITY_LENGTH = 200


class TransportError(RuntimeError):
    """A transport could not open, read or write."""


class Transport(ABC):
    """Bytes-level connection to one instrument."""

    name = "transport"
    address = ""

    def open(self) -> None:
        """Open the connection. Idempotent implementations are preferred."""

    def close(self) -> None:
        """Release the connection. Must not raise when already closed."""

    @abstractmethod
    def write(self, data: str) -> None:
        raise NotImplementedError

    @abstractmethod
    def read(self, timeout: Optional[float] = None) -> str:
        raise NotImplementedError

    def query(self, command: str, timeout: float = 1.0) -> str:
        line = command if command.endswith("\n") else command + "\n"
        self.write(line)
        return self.read(timeout)

    def describe(self) -> dict:
        return {"type": self.name, "address": self.address}

    def __enter__(self):
        self.open()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False


class MemoryTransport(Transport):
    """In-memory transport for tests and for dry-run drivers."""

    name = "memory"

    def __init__(self, address: str = "memory", responses=None, opens: bool = True):
        self.address = address
        self.responses = dict(responses or {})
        self.opens = opens
        self.opened = False
        self.writes: list[str] = []

    def open(self) -> None:
        if not self.opens:
            raise TransportError(f"cannot open {self.address}")
        self.opened = True

    def close(self) -> None:
        self.opened = False

    def write(self, data: str) -> None:
        if not self.opened:
            raise TransportError(f"{self.address} is not open")
        self.writes.append(data)

    def read(self, timeout: Optional[float] = None) -> str:
        if not self.opened:
            raise TransportError(f"{self.address} is not open")
        if not self.writes:
            return ""
        command = self.writes[-1].strip()
        reply = self.responses.get(command, "")
        if isinstance(reply, list):
            return reply.pop(0) if reply else ""
        return reply


class SerialTransport(Transport):
    """Python-serial connection (USB-serial instruments such as the MP711057)."""

    name = "serial"

    def __init__(self, port: str, baudrate: int = 115200, timeout: float = 1.0):
        self.address = port
        self.baudrate = int(baudrate)
        self.timeout = float(timeout)
        self._serial = None

    def open(self) -> None:
        if self._serial is not None:
            return
        try:
            import serial  # noqa: PLC0415 - optional hardware dependency
        except Exception as exc:  # noqa: BLE001
            raise TransportError(f"pyserial unavailable: {exc}") from exc
        try:
            self._serial = serial.Serial(
                self.address, self.baudrate, timeout=self.timeout, write_timeout=self.timeout
            )
        except Exception as exc:  # noqa: BLE001
            raise TransportError(f"cannot open {self.address}: {exc}") from exc

    def close(self) -> None:
        if self._serial is not None:
            try:
                self._serial.close()
            except Exception:  # noqa: BLE001 - close is best effort
                pass
            self._serial = None

    def write(self, data: str) -> None:
        if self._serial is None:
            raise TransportError(f"{self.address} is not open")
        try:
            self._serial.write(data.encode("ascii", errors="replace"))
        except Exception as exc:  # noqa: BLE001
            raise TransportError(f"write failed: {exc}") from exc

    def read(self, timeout: Optional[float] = None) -> str:
        if self._serial is None:
            raise TransportError(f"{self.address} is not open")
        if timeout is not None:
            self._serial.timeout = float(timeout)
        try:
            raw = self._serial.readline()
        except Exception as exc:  # noqa: BLE001
            raise TransportError(f"read failed: {exc}") from exc
        return raw.decode("ascii", errors="replace") if isinstance(raw, bytes) else str(raw)


class VisaTransport(Transport):
    """PyVISA resource (USB/ASRL/TCP instruments)."""

    name = "visa"

    def __init__(self, resource: str, timeout_ms: int = 1000):
        self.address = resource
        self.timeout_ms = int(timeout_ms)
        self._resource = None

    def open(self) -> None:
        if self._resource is not None:
            return
        try:
            import pyvisa  # noqa: PLC0415 - optional hardware dependency
        except Exception as exc:  # noqa: BLE001
            raise TransportError(f"pyvisa unavailable: {exc}") from exc
        try:
            manager = pyvisa.ResourceManager()
            resource = manager.open_resource(self.address)
            resource.timeout = self.timeout_ms
            self._resource = resource
        except Exception as exc:  # noqa: BLE001
            raise TransportError(f"cannot open {self.address}: {exc}") from exc

    def close(self) -> None:
        if self._resource is not None:
            try:
                self._resource.close()
            except Exception:  # noqa: BLE001
                pass
            self._resource = None

    def write(self, data: str) -> None:
        if self._resource is None:
            raise TransportError(f"{self.address} is not open")
        try:
            self._resource.write(data)
        except Exception as exc:  # noqa: BLE001
            raise TransportError(f"write failed: {exc}") from exc

    def read(self, timeout: Optional[float] = None) -> str:
        if self._resource is None:
            raise TransportError(f"{self.address} is not open")
        try:
            if timeout is not None:
                self._resource.timeout = int(float(timeout) * 1000)
            return str(self._resource.read())
        except Exception as exc:  # noqa: BLE001
            raise TransportError(f"read failed: {exc}") from exc


class TcpTransport(Transport):
    """Raw TCP socket, useful for LAN instruments and simulators."""

    name = "tcp"

    def __init__(self, host: str, port: int, timeout: float = 1.0):
        self.address = f"{host}:{int(port)}"
        self.host = host
        self.port = int(port)
        self.timeout = float(timeout)
        self._socket = None

    def open(self) -> None:
        if self._socket is not None:
            return
        try:
            self._socket = socket.create_connection((self.host, self.port), timeout=self.timeout)
        except OSError as exc:
            raise TransportError(f"cannot open {self.address}: {exc}") from exc

    def close(self) -> None:
        if self._socket is not None:
            try:
                self._socket.close()
            except OSError:
                pass
            self._socket = None

    def write(self, data: str) -> None:
        if self._socket is None:
            raise TransportError(f"{self.address} is not open")
        try:
            self._socket.sendall(data.encode("ascii", errors="replace"))
        except OSError as exc:
            raise TransportError(f"write failed: {exc}") from exc

    def read(self, timeout: Optional[float] = None) -> str:
        if self._socket is None:
            raise TransportError(f"{self.address} is not open")
        if timeout is not None:
            self._socket.settimeout(float(timeout))
        try:
            return self._socket.recv(4096).decode("ascii", errors="replace")
        except OSError as exc:
            raise TransportError(f"read failed: {exc}") from exc


def _clean(text) -> str:
    text = str(text or "")
    text = "".join(ch for ch in text if ch.isprintable())
    return text.strip()[:MAX_IDENTITY_LENGTH]


def parse_identity(raw: str) -> dict:
    """Parse a ``*IDN?`` reply without guessing beyond the standard fields."""
    raw = _clean(raw)
    if not raw:
        return {}
    parts = [part.strip() for part in re.split(r"[,;]", raw) if part.strip()]
    identity = {"raw": raw}
    if parts:
        identity["vendor"] = parts[0]
    if len(parts) > 1:
        identity["model"] = parts[1]
    if len(parts) > 2:
        identity["serial"] = parts[2]
    for part in parts[3:]:
        if ":" in part:
            key, _, value = part.partition(":")
            if key.strip().lower() in ("fv", "fw", "version"):
                identity["firmware"] = value.strip()
    return identity


def probe_identity(transport: Transport, timeout: float = 1.0) -> dict:
    """Issue the read-only ``*IDN?`` query and parse the reply.

    This is the only command the catalog sends.  It never changes output,
    configuration or stored state, so an unknown instrument can be identified
    safely before any driver is written.
    """
    opened_here = False
    try:
        transport.open()
        opened_here = True
    except Exception as exc:  # noqa: BLE001 - unreachable is a normal result
        return {"ok": False, "error": f"open failed: {exc}"}
    try:
        raw = transport.query("*IDN?", timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"identity query failed: {exc}"}
    finally:
        if opened_here:
            transport.close()
    raw = _clean(raw)
    if not raw:
        return {"ok": False, "error": "no identity reply"}
    return {"ok": True, "raw": raw, "identity": parse_identity(raw)}


def list_serial_ports() -> list[dict]:
    """Enumerate serial ports without opening them."""
    try:
        from serial.tools import list_ports  # noqa: PLC0415
    except Exception:  # noqa: BLE001
        return []
    ports = []
    try:
        for item in list_ports.comports():
            ports.append({
                "port": item.device,
                "description": item.description,
                "hwid": item.hwid,
                "vid": f"{item.vid:04X}" if item.vid is not None else None,
                "pid": f"{item.pid:04X}" if item.pid is not None else None,
                "serial_number": item.serial_number,
                "manufacturer": item.manufacturer,
                "product": item.product,
            })
    except Exception:  # noqa: BLE001 - enumeration is informative, never fatal
        return []
    return ports


def list_visa_resources() -> list[dict]:
    """Enumerate VISA resources. Does not open or query them."""
    try:
        import pyvisa  # noqa: PLC0415
    except Exception:  # noqa: BLE001
        return []
    manager = None
    try:
        manager = pyvisa.ResourceManager()
        return [{"resource": name} for name in manager.list_resources()]
    except Exception:  # noqa: BLE001
        return []
    finally:
        if manager is not None:
            try:
                manager.close()
            except Exception:  # noqa: BLE001
                pass


def _visa_asrl_port(resource: str) -> Optional[str]:
    match = re.match(r"ASRL(\d+)::INSTR$", str(resource or ""), re.IGNORECASE)
    return f"COM{match.group(1)}" if match else None


def candidate_transports(serial_ports=None, visa_resources=None) -> list[Transport]:
    """Build (unopened) transports from enumeration results, without duplicates."""
    serial_ports = list_serial_ports() if serial_ports is None else serial_ports
    visa_resources = list_visa_resources() if visa_resources is None else visa_resources
    transports: list[Transport] = []
    serial_by_port = {}
    for item in serial_ports:
        transport = SerialTransport(str(item["port"]), baudrate=int(item.get("baudrate") or 115200))
        serial_by_port[str(item["port"]).upper()] = transport
        transports.append(transport)
    for item in visa_resources:
        resource = str(item.get("resource") or "")
        if not resource:
            continue
        serial_port = _visa_asrl_port(resource)
        if serial_port and serial_port.upper() in serial_by_port:
            # The same physical port is already represented by SerialTransport.
            continue
        transports.append(VisaTransport(resource))
    return transports
