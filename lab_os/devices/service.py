"""Default device registry composition.

Add a new device by implementing a DeviceAdapter and registering it here. The
campaign/optimizer/scheduler code must depend on capability names, not on these
concrete classes.
"""
from __future__ import annotations

from core.video import CAMERA_REGISTRY, get_video_manager
from devices.adapters.camera import CameraAdapter
from devices.adapters.laser import JasperLaserAdapter, SmallLaserAdapter
from devices.adapters.power import PowerProxyAdapter
from devices.opcua import opcua_adapter_from_profile
from devices.profile_adapter import ProfileReadOnlyAdapter
from devices.sila2 import sila2_adapter_from_profile
from devices.driver_adapter import ApprovedDriverAdapter, BoundDriverAdapter
from devices.registry import DeviceRegistry, create_registry

_registry: DeviceRegistry | None = None
_catalog = None


def _bound_driver_adapter(profile: dict, driver: dict) -> BoundDriverAdapter | None:
    """Delegate to the DC-owned device when this driver is an active DC binding.

    The DC runtime keeps a persistent transport for the binding; creating a
    second per-command adapter would fail to open the same serial port.
    """
    from devices import dc_driver  # noqa: PLC0415
    from devices.bindings import get_binding_store  # noqa: PLC0415

    device_id = f"driver:{profile.get('profile_id')}"
    binding = get_binding_store().find_by_device_id(device_id)
    if not binding or (binding.get("runtime") or {}).get("type") != "driver":
        return None
    try:
        device = dc_driver.device_for_binding(binding)
    except Exception:  # noqa: BLE001 - fall back to the per-command adapter
        return None
    return BoundDriverAdapter(device)


def _verified_profile_adapters():
    try:
        from instruments.drivers import driver_view  # noqa: PLC0415
        from instruments.profiles import InstrumentProfileStore  # noqa: PLC0415
        profiles = InstrumentProfileStore().list_profiles()
        adapters = []
        for profile in profiles:
            if profile.get("status") != "verified":
                continue
            driver = driver_view(profile)
            if driver is not None and driver.get("status") == "approved":
                try:
                    adapters.append(
                        _bound_driver_adapter(profile, driver)
                        or ApprovedDriverAdapter(driver, profile)
                    )
                except Exception:
                    pass
                continue
            opcua = opcua_adapter_from_profile(profile)
            if opcua is not None:
                adapters.append(opcua)
                continue
            sila = sila2_adapter_from_profile(profile)
            if sila is not None:
                adapters.append(sila)
                continue
            try:
                adapters.append(ProfileReadOnlyAdapter(profile))
            except Exception:
                continue
        return adapters
    except Exception as exc:  # noqa: BLE001 - a broken local profile store must not break devices
        print(f"[Devices] Could not load instrument profiles: {exc}")
        return []


def build_default_registry() -> DeviceRegistry:
    manager = get_video_manager()
    adapters = [PowerProxyAdapter()]
    adapters.extend(CameraAdapter(cam_id, manager) for cam_id in CAMERA_REGISTRY)
    adapters.append(SmallLaserAdapter())
    adapters.append(JasperLaserAdapter())
    adapters.extend(_verified_profile_adapters())
    return create_registry(adapters)


def refresh_profile_adapters() -> list[str]:
    """Register/unregister profile-backed read-only adapters after verification."""
    registry = get_registry()
    desired = {adapter.device_id: adapter for adapter in _verified_profile_adapters()}
    for adapter in registry.all():
        if (adapter.device_id.startswith("profile:")
                or adapter.device_id.startswith("driver:")) \
                and adapter.device_id not in desired:
            registry.unregister(adapter.device_id)
    for device_id, adapter in desired.items():
        registry.register(adapter, replace=True)
    return sorted(desired)


def get_registry() -> DeviceRegistry:
    global _registry
    if _registry is None:
        _registry = build_default_registry()
    return _registry


def get_catalog():
    """Discovery catalog over attached transports (read-only, no registry writes)."""
    global _catalog
    if _catalog is None:
        from devices.catalog import DeviceCatalog
        _catalog = DeviceCatalog()
    return _catalog
