"""Device admission for every caller, built on ``services.leases``.

* Runs (temperature control, autonomous loop, protocol, agent scripts) hold
  leases for as long as they run.
* A manual change (web UI, device API) holds a transient lease for the change
  itself, so it fails with ``HardwareBusyError`` while a run owns the device.
* A global setting change (VLM provider, all cameras) is refused while any run
  holds a lease.
"""

from contextlib import contextmanager
from math import isfinite

from services import leases
from services.leases import HardwareBusyError  # noqa: F401 - re-exported for callers

RUN_KINDS = {"temperature", "autonomous_loop", "protocol", "script"}


def _busy_message(active):
    first = active[0]
    return (f"{first['owner']} ({first['kind']}) controls {first['resource']}. "
            "Stop it and wait for it to finish.")


@contextmanager
def hardware_change(resources=None, *, camera=None, kind="manual"):
    """Hold the devices a manual change touches for the duration of the change.

    With no resources the change is global and is refused while any run holds
    a lease.
    """
    wanted = list(resources or [])
    if camera:
        wanted.append(leases.camera(camera))
    if not wanted:
        active = leases.any_active(kinds=RUN_KINDS)
        if active:
            raise HardwareBusyError(_busy_message(active))
        yield None
        return
    with leases.transient(wanted, kind=kind) as lease:
        yield lease


def reserve_temperature_hardware(camera, channel="CH1", owner=None, device_id=None):
    """Claim the DC channel and camera before preflight; the worker releases it."""
    from services.experiment_service import get_run_state

    if get_run_state().is_running:
        raise HardwareBusyError("Experiment recording is already running. Stop it before starting temperature control.")
    import uuid

    owner = owner or f"temperature:{uuid.uuid4().hex[:12]}"
    return leases.Lease([leases.dc(channel, device_id=device_id), leases.camera(camera)],
                        owner, "temperature",
                        note=f"temperature control on {channel}/{camera}")


def release_temperature_hardware(lease):
    if lease is not None:
        lease.release()


def loop_resources(plan):
    """The loop may switch every DC channel and the 808 laser off, so it holds them all."""
    cams = {str(plan.get("cam_id"))} if plan.get("cam_id") else set()
    for round_cfg in plan.get("rounds") or []:
        cams.add(str(round_cfg.get("cam", "cam1")))
    return ([leases.dc("*"), "laser:808"]
            + [leases.camera(cam) for cam in sorted(cams) if cam.startswith("cam")])


def check_dc_idle(power, channel):
    """Reject an already-energized supply and report whether it is connected."""
    if not power.is_connected():
        return False
    channels = ("CH1", "CH2") if power.active == "spd3303c" else (channel,)
    for output in channels:
        voltage, current, output_on = power.read_hardware_params(output)
        if output_on:
            raise HardwareBusyError("DC output is already on. Turn it off before starting the experiment.")
        try:
            voltage, current = float(voltage), float(current)
        except (TypeError, ValueError) as e:
            raise HardwareBusyError("Cannot confirm DC output is off.") from e
        if not isfinite(voltage) or not isfinite(current):
            raise HardwareBusyError("Cannot confirm DC output is off.")
        if abs(voltage) > 0.1 or abs(current) > 0.01:
            raise HardwareBusyError("DC output is already on. Turn it off before starting the experiment.")
    return True
