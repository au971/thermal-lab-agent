"""Independent power-safety watchdog.

Run this in a separate terminal alongside the backend for any unattended run:

    python power_watchdog.py [--port COM4]

It checks the backend health every 2 s.

* Backend unreachable for ~6 s (crash, kill, deadlock): it opens the devices
  itself and makes them safe, lasers first:
  - Jasper X0: closes the shutter (``:las:shut clos``) and logs the readback.
    It sends nothing else: no power setpoint, no emission command.
  - 808 nm module: asserts the serial break (laser off) and keeps the port
    open while the backend is down. The module reads an idle line as "on", so
    closing the port could switch it back on. The port is released once the
    backend answers again, so the backend can take it over.
  - MP711057 over its CH340 serial port (OUTP OFF / CURR 0 / VOLT 0) and the
    SPD3303C over VISA (both channels OFF).
  It never touches a port while the backend is alive.
* Backend alive: it reads ``GET /api/leases`` and force-releases any lease
  whose heartbeat is more than ``LEASE_GRACE_SEC`` overdue (the backend's own
  lease watchdog normally handles them within a second; this is the backstop
  for a stuck watchdog thread). Releasing runs the lease's safe action.

The MP port is auto-detected by USB VID/PID (CH340, 1A86:7523); `--port`
overrides it. The SPD is found by its VISA resource (USB 0xF4EC:0x1430);
`--spd-resource` overrides it. The Jasper port is ``jasper_port`` from the
config, else any PL2303 (067B:23A3) that answers ``*IDN?`` as a Fluence Jasper;
`--jasper-port` overrides it. The 808 module is the CP2102 (10C4) port;
`--laser-port` overrides it.
"""

import argparse
import time
from datetime import datetime, timezone
from urllib.parse import quote

import requests
import serial
from serial.tools import list_ports

from config import backend_url, get

BACKEND = backend_url()
BACKEND_HEALTH = f"{BACKEND}/api/ui/auth-token"
BAUD = 115200
SPD_RESOURCE_HINT = "0xF4EC::0x1430"
LEASE_GRACE_SEC = 10.0
LASER_808_BAUD = 1200
JASPER_VID_PID = (0x067B, 0x23A3)

# The watchdog must not fire while the backend is still booting (it would race
# for the serial port), so it only starts enforcing after it has seen the
# backend alive once, or after this grace period if the backend never appears.
STARTUP_GRACE_SEC = 60.0


def find_port() -> str:
    """Return the CH340 serial port, or '' if none is plugged in."""
    for info in list_ports.comports():
        if (info.vid == 0x1A86 and info.pid == 0x7523) or "CH340" in (info.description or ""):
            return info.device
    return ""


def find_808_port() -> str:
    """Return the 808 module's CP2102 port, or '' if none is plugged in."""
    for info in list_ports.comports():
        desc = (info.description or "").upper()
        hwid = (info.hwid or "").upper()
        if "CP2102" in desc or "SILICON LABS" in desc or "10C4" in hwid:
            return info.device
    return ""


def jasper_ports(override: str = "") -> list:
    """Candidate Jasper ports: the override, else the configured port, then any PL2303."""
    if override:
        return [override]
    ports = []
    configured = str(get("jasper_port", "") or "").strip()
    if configured:
        ports.append(configured)
    for info in list_ports.comports():
        if (info.vid, info.pid) == JASPER_VID_PID and info.device not in ports:
            ports.append(info.device)
    return ports


def backend_token():
    """The backend's auth token, or None when the backend is unreachable."""
    try:
        response = requests.get(BACKEND_HEALTH, timeout=2)
    except Exception:
        return None
    try:
        return (response.json() or {}).get("token") or ""
    except Exception:
        return ""


def backend_alive() -> bool:
    return backend_token() is not None


def _epoch(stamp):
    try:
        value = datetime.fromisoformat(str(stamp))
    except (TypeError, ValueError):
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.timestamp()


def release_overdue_leases(token, now=None):
    """Force-release leases whose heartbeat stopped more than the grace ago."""
    now = time.time() if now is None else now
    headers = {"X-Auth-Token": token or "", "X-Lab-Actor": "power watchdog"}
    try:
        leases = requests.get(f"{BACKEND}/api/leases", headers=headers, timeout=2).json().get("leases") or []
    except Exception as e:
        print(f"[Watchdog] cannot read leases: {e}")
        return []
    released = []
    for lease in leases:
        expires = _epoch(lease.get("expires_at"))
        if expires is None or now - expires < LEASE_GRACE_SEC:
            continue
        resource = str(lease.get("resource") or "")
        try:
            response = requests.post(f"{BACKEND}/api/leases/{quote(resource, safe='')}/release",
                                     headers=headers, timeout=10)
            if response.status_code < 300:
                released.append(resource)
                print(f"[Watchdog] lease {resource} ({lease.get('owner')}) overdue -> released")
        except Exception as e:
            print(f"[Watchdog] cannot release {resource}: {e}")
    return released


def find_spd_resource(rm) -> str:
    try:
        resources = rm.list_resources()
    except Exception:
        return ""
    return next((r for r in resources if SPD_RESOURCE_HINT.lower() in r.lower()), "")


def force_off_spd(resource: str = "") -> bool:
    """Both SPD3303C channels OFF over VISA. Returns True when the writes went out."""
    try:
        import pyvisa  # noqa: PLC0415
        rm = pyvisa.ResourceManager()
    except Exception as e:
        print(f"[Watchdog] pyvisa unavailable; cannot force SPD off: {e}")
        return False
    resource = resource or find_spd_resource(rm)
    if not resource:
        print("[Watchdog] no SPD3303C found on VISA")
        return False
    inst = None
    try:
        inst = rm.open_resource(resource)
        inst.timeout = 2000
        for channel in ("CH1", "CH2"):
            inst.write(f"OUTP {channel},OFF")
            time.sleep(0.1)
        print(f"[Watchdog] backend down -> SPD3303C outputs OFF ({resource})")
        return True
    except Exception as e:
        print(f"[Watchdog] SPD force-off failed: {e}")
        return False
    finally:
        try:
            if inst is not None:
                inst.close()
        except Exception:
            pass


def close_jasper_shutter(override: str = "") -> bool:
    """Close the Jasper X0 shutter. True when the readback says it is closed.

    A port is used only after it identifies as a Fluence Jasper, so a wrong
    configured port never receives the command.
    """
    candidates = jasper_ports(override)
    if not candidates:
        print("[Watchdog] no Jasper port found")
        return False
    baud = int(get("jasper_baud", 115200) or 115200)
    for port in candidates:
        try:
            s = serial.Serial(port, baud, timeout=2.0, write_timeout=1.0)
        except Exception as e:
            print(f"[Watchdog] cannot open Jasper port {port}: {e}")
            continue
        try:
            s.reset_input_buffer()
            s.write(b"*IDN?\n")
            ident = s.readline().decode("utf-8", errors="replace").strip()
            if "FLUENCE" not in ident.upper() or "JASPER" not in ident.upper():
                continue
            s.write(b":las:shut clos; *STB?\n")
            s.readline()
            s.write(b":las:shut?\n")
            readback = s.readline().decode("utf-8", errors="replace").strip()
            closed = "CLOS" in readback.upper()
            print(f"[Watchdog] backend down -> Jasper shutter close ({port}, readback {readback!r})")
            return closed
        except Exception as e:
            print(f"[Watchdog] Jasper shutter close failed on {port}: {e}")
        finally:
            try:
                s.close()
            except Exception:
                pass
    print("[Watchdog] no Jasper answered; shutter not confirmed closed")
    return False


def hold_808_off(held=None, override: str = ""):
    """Assert the 808 module's serial break (laser off) and keep the port open.

    Returns the open port to pass back on the next call, or None when no
    module was found. The port stays open on purpose: see the module docstring.
    """
    if held is not None and getattr(held, "is_open", False):
        try:
            held.break_condition = True
            return held
        except Exception as e:
            print(f"[Watchdog] 808 hold lost: {e}")
            release_808(held)
    port = override or find_808_port()
    if not port:
        print("[Watchdog] no 808 laser port found")
        return None
    try:
        s = serial.Serial(port, LASER_808_BAUD, timeout=1)
        s.break_condition = True
    except Exception as e:
        print(f"[Watchdog] cannot hold 808 laser off on {port}: {e}")
        return None
    print(f"[Watchdog] backend down -> 808 laser off, holding {port}")
    return s


def release_808(held) -> None:
    """Hand the 808 port back to the backend."""
    if held is None:
        return
    try:
        held.close()
    except Exception:
        pass


def force_off(port: str) -> None:
    if not port:
        print("[Watchdog] no CH340 port found; cannot force output OFF")
        return
    try:
        s = serial.Serial(port, BAUD, timeout=1.0, write_timeout=1.0)
    except Exception as e:
        print(f"[Watchdog] cannot open {port}: {e}")
        return
    try:
        time.sleep(0.2)
        s.write(b"OUTP OFF\n")
        time.sleep(0.1)
        s.write(b"CURR 0.000\n")
        time.sleep(0.1)
        s.write(b"VOLT 0.000\n")
        time.sleep(0.2)
        s.reset_input_buffer()
        s.write(b"OUTP?\n")
        time.sleep(0.2)
        out = s.read(64).decode("ascii", errors="ignore").strip()
        print(f"[Watchdog] backend down -> forced output OFF (OUTP? {out})")
    except Exception as e:
        print(f"[Watchdog] force-off failed: {e}")
    finally:
        try:
            s.close()
        except Exception:
            pass


def force_all_safe(args, port, laser_hold):
    """Lasers first, then the DC supplies.

    Returns the (re-detected) MP port and the 808 port the watchdog now holds.
    """
    close_jasper_shutter(args.jasper_port)
    laser_hold = hold_808_off(laser_hold, args.laser_port)
    if not args.port:
        port = find_port() or port
    force_off(port)
    force_off_spd(args.spd_resource)
    return port, laser_hold


def main():
    parser = argparse.ArgumentParser(description="Independent power and laser watchdog")
    parser.add_argument("--port", default="", help="serial port override (default: auto-detect CH340)")
    parser.add_argument("--spd-resource", default="", help="SPD3303C VISA resource (default: auto-detect)")
    parser.add_argument("--jasper-port", default="", help="Jasper X0 serial port (default: config, then PL2303)")
    parser.add_argument("--laser-port", default="", help="808 laser serial port (default: auto-detect CP2102)")
    args = parser.parse_args()

    port = args.port or find_port()
    print(f"[Watchdog] started; monitoring backend, lasers and DC output (port: {port or 'not found yet'})")

    fails = 0
    seen_alive = False
    started = time.time()
    laser_hold = None
    while True:
        token = backend_token()
        if token is not None:
            fails = 0
            seen_alive = True
            if laser_hold is not None:
                release_808(laser_hold)
                laser_hold = None
                print("[Watchdog] backend back -> 808 port released")
            release_overdue_leases(token)
        else:
            # Before the first successful health check the backend may simply
            # still be booting; only enforce after the grace period.
            if not seen_alive and time.time() - started < STARTUP_GRACE_SEC:
                time.sleep(2)
                continue
            fails += 1
            if fails >= 3:
                print("[Watchdog] backend unreachable, making lasers and outputs safe")
                port, laser_hold = force_all_safe(args, port, laser_hold)
                fails = 0
                time.sleep(5)
        time.sleep(2)


if __name__ == "__main__":
    main()
