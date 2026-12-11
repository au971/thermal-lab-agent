"""Discovery catalog for physical instruments.

The catalog answers a different question than the device registry: the registry
lists devices the harness already knows how to drive, while the catalog lists
what is actually attached (ports, VISA resources, LAN endpoints), including
instruments with no driver yet.  Entries are read-only descriptors; discovery
never changes output or configuration.

An unknown instrument is reported as ``unknown`` with whatever identity the
read-only ``*IDN?`` query returned, plus suggested roles.  That record is the
input to driver work and human confirmation, not an invitation to guess.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Iterable, Optional

from devices.transport import (
    Transport,
    candidate_transports,
    list_serial_ports,
    list_visa_resources,
    probe_identity,
)


KNOWN_IDENTITIES = (
    {
        "match": ("mp711057", "multicomp"),
        "device_id": "dc",
        "kind": "power_supply",
        "profile": "Multicomp Pro MP711057",
        "driver": "core.power_supply_mp711057",
        "capabilities": ["set_output", "read_state", "set_protection"],
    },
    {
        "match": ("spd3303", "siglent spd"),
        "device_id": "dc",
        "kind": "power_supply",
        "profile": "Siglent SPD3303C",
        "driver": "core.power_supply",
        "capabilities": ["set_output", "read_state", "set_protection"],
    },
    {
        "match": ("jasper", "fluence"),
        "device_id": "jasper",
        "kind": "laser",
        "profile": "Fluence Jasper X0",
        "driver": "core.jasper_controller",
        "capabilities": ["read_state", "set_shutter", "set_power"],
    },
)

_SUGGESTIONS = (
    ("ch340", "USB-serial bridge; often a SCPI power supply or controller", "serial_scpi"),
    ("cp210", "USB-serial bridge; the lab laser controller uses CP2102", "laser_controller"),
    ("ftdi", "USB-serial bridge; identify with *IDN? before use", "serial_scpi"),
    ("usbtmc", "USBTMC instrument; identify with *IDN? before use", "usbtmc"),
)


@dataclass
class CatalogEntry:
    entry_id: str
    transport: dict
    port: dict = field(default_factory=dict)
    probe: Optional[dict] = None
    identity: dict = field(default_factory=dict)
    device: Optional[dict] = None
    configured_role: Optional[dict] = None
    suggestions: list = field(default_factory=list)
    status: str = "unknown"
    read_only: bool = True
    reasons: list = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "entry_id": self.entry_id,
            "transport": self.transport,
            "port": self.port,
            "probe": self.probe,
            "identity": self.identity,
            "known": self.status == "known",
            "device": self.device,
            "configured_role": self.configured_role,
            "suggestions": self.suggestions,
            "status": self.status,
            "read_only": self.read_only,
            "reasons": self.reasons,
        }


def _configured_roles(config_get: Callable) -> dict[str, dict]:
    roles = {}
    try:
        port = str(config_get("mp711057_port") or "").strip().upper()
    except Exception:  # noqa: BLE001 - config is optional
        port = ""
    if port:
        roles[port] = {
            "device_id": "dc", "kind": "power_supply",
            "profile": "Multicomp Pro MP711057", "source": "config:mp711057_port",
        }
    try:
        port = str(config_get("jasper_port") or "").strip().upper()
    except Exception:  # noqa: BLE001
        port = ""
    if port:
        roles[port] = {
            "device_id": "jasper", "kind": "laser",
            "profile": "Fluence Jasper X0", "source": "config:jasper_port",
        }
    return roles


def _match_identity(identity: dict, known: Iterable[dict]) -> Optional[dict]:
    haystack = " ".join(
        str(identity.get(key) or "") for key in ("raw", "vendor", "model")
    ).lower()
    if not haystack.strip():
        return None
    for item in known:
        if any(token in haystack for token in item["match"]):
            return {
                "device_id": item["device_id"],
                "kind": item["kind"],
                "profile": item["profile"],
                "driver": item["driver"],
                "capabilities": list(item["capabilities"]),
                "source": "idn",
            }
    return None


def _suggestions(port: dict) -> list:
    haystack = " ".join(
        str(port.get(key) or "") for key in ("description", "hwid", "manufacturer", "product")
    ).lower()
    suggestions = []
    for token, note, role in _SUGGESTIONS:
        if token in haystack:
            suggestions.append({"role": role, "note": note, "matched": token})
    return suggestions


class DeviceCatalog:
    """Enumerate attached instruments and identify them read-only."""

    def __init__(
        self,
        serial_ports: Optional[Callable[[], list]] = None,
        visa_resources: Optional[Callable[[], list]] = None,
        config_get: Optional[Callable] = None,
        known: Iterable[dict] = KNOWN_IDENTITIES,
    ):
        self._serial_ports = serial_ports or list_serial_ports
        self._visa_resources = visa_resources or list_visa_resources
        if config_get is None:
            try:
                from config import get as config_get  # noqa: PLC0415
            except Exception:  # noqa: BLE001
                config_get = lambda _key, default=None: default  # noqa: E731
        self._config_get = config_get
        self._known = tuple(known)

    def scan(
        self,
        probe: bool = False,
        include_visa: bool = True,
        timeout: float = 1.0,
        _transports: Optional[list[Transport]] = None,
    ) -> dict:
        """Return a catalog snapshot.

        ``probe`` sends only ``*IDN?`` to each candidate.  It is opt-in because
        opening a port can disturb a device another process is already using.
        """
        try:
            ports = list(self._serial_ports())
        except Exception as exc:  # noqa: BLE001
            ports, serial_error = [], str(exc)
        else:
            serial_error = None
        try:
            visa = list(self._visa_resources()) if include_visa else []
        except Exception as exc:  # noqa: BLE001
            visa, visa_error = [], str(exc)
        else:
            visa_error = None

        transports = _transports if _transports is not None else candidate_transports(ports, visa)
        roles = _configured_roles(self._config_get)
        port_by_address = {str(item.get("port")).upper(): item for item in ports}
        entries = []
        for transport in transports:
            address = str(transport.address)
            port = port_by_address.get(address.upper(), {})
            configured = roles.get(address.upper())
            entry = CatalogEntry(
                entry_id=f"{transport.name}:{address}",
                transport=transport.describe(),
                port=port,
                configured_role=configured,
                suggestions=_suggestions(port),
            )
            if configured:
                entry.status = "configured"
                entry.reasons.append("matched by configuration, not by identity probe")

            if probe:
                result = probe_identity(transport, timeout=timeout)
                entry.probe = result
                if result.get("ok"):
                    entry.identity = result.get("identity") or {}
                    matched = _match_identity(entry.identity, self._known)
                    if matched:
                        entry.device = matched
                        entry.status = "known"
                        entry.reasons = [reason for reason in entry.reasons
                                         if not reason.startswith("matched by configuration")]
                    else:
                        entry.device = None
                        entry.status = "unknown"
                        if configured:
                            entry.reasons.append(
                                "identity does not match the configured role; confirm before use"
                            )
                else:
                    entry.status = "unreachable"
                    entry.reasons.append(result.get("error") or "identity probe failed")

            entries.append(entry.as_dict())

        summary = {
            "total": len(entries),
            "known": sum(1 for item in entries if item["status"] == "known"),
            "configured": sum(1 for item in entries if item["status"] == "configured"),
            "unknown": sum(1 for item in entries if item["status"] == "unknown"),
            "unreachable": sum(1 for item in entries if item["status"] == "unreachable"),
            "probed": bool(probe),
        }
        result = {"entries": entries, "summary": summary, "errors": {}}
        if serial_error:
            result["errors"]["serial"] = serial_error
        if visa_error:
            result["errors"]["visa"] = visa_error
        return result


def build_catalog_probe(responses: dict[str, str]) -> list[Transport]:
    """Test helper: transports backed by in-memory identity responses."""
    from devices.transport import MemoryTransport  # noqa: PLC0415
    return [
        MemoryTransport(address, responses={"*IDN?": reply}, opens=True)
        for address, reply in responses.items()
    ]
