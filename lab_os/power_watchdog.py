"""Independent power-safety watchdog.

Run this in a separate terminal alongside the backend for any unattended run:

    python power_watchdog.py [--port COM4]

It checks the backend health every 2 s.

* Backend unreachable for ~6 s (crash, kill, deadlock): it opens the supplies
  itself and forces every output off -- the MP711057 over its CH340 serial
  port (OUTP OFF / CURR 0 / VOLT 0) and the SPD3303C over VISA (both channels
  OFF). It never touches a port while the backend is alive.
* Backend alive: it reads ``GET /api/leases`` and force-releases any lease
  whose heartbeat is more than ``LEASE_GRACE_SEC`` overdue (the backend's own
  lease watchdog normally handles them within a second; this is the backstop
  for a stuck watchdog thread). Releasing runs the lease's safe action.

The MP port is auto-detected by USB VID/PID (CH340, 1A86:7523); `--port`
overrides it. The SPD is found by its VISA resource (USB 0xF4EC:0x1430);
`--spd-resource` overrides it.
"""

import argparse
import time
from datetime import datetime, timezone
from urllib.parse import quote

import requests
import serial
from serial.tools import list_ports

from config import backend_url

BACKEND = backend_url()
BACKEND_HEALTH = f"{BACKEND}/api/ui/auth-token"
BAUD = 115200
SPD_RESOURCE_HINT = "0xF4EC::0x1430"
LEASE_GRACE_SEC = 10.0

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


def main():
    parser = argparse.ArgumentParser(description="Independent DC power watchdog")
    parser.add_argument("--port", default="", help="serial port override (default: auto-detect CH340)")
    parser.add_argument("--spd-resource", default="", help="SPD3303C VISA resource (default: auto-detect)")
    args = parser.parse_args()

    port = args.port or find_port()
    print(f"[Watchdog] started; monitoring backend and DC output (port: {port or 'not found yet'})")

    fails = 0
    seen_alive = False
    started = time.time()
    while True:
        token = backend_token()
        if token is not None:
            fails = 0
            seen_alive = True
            release_overdue_leases(token)
        else:
            # Before the first successful health check the backend may simply
            # still be booting; only enforce after the grace period.
            if not seen_alive and time.time() - started < STARTUP_GRACE_SEC:
                time.sleep(2)
                continue
            fails += 1
            if fails >= 3:
                print("[Watchdog] backend unreachable, forcing output off")
                if not args.port:
                    port = find_port() or port
                force_off(port)
                force_off_spd(args.spd_resource)
                fails = 0
                time.sleep(5)
        time.sleep(2)


if __name__ == "__main__":
    main()
