# Driver HIL acceptance (MP711057)

This is the human-run acceptance for a new external DC driver. It is deliberately
not automated: the operator arms a brief output cycle. Do not run it during an
experiment, campaign or temperature-control run.

## Safety preconditions

- No active experiment, campaign, temperature run or VLM monitor.
- The PSU is physically connected; read its front panel and confirm output is OFF.
- The driver targets the port the device is actually on.
- If a built-in binding (for example `dc_mp711057`) owns that port, click **Disable** on it
  in the Devices panel first. The HIL runner opens the real port.
- The instrument profile is verified and contains the write commands, bounds and `safety.all_off_command`.
- Read the `hil/plan` output before arming. The default trial is at most 0.5 V / 0.1 A (and at most 5% of the
  profile's maximum);
  this acceptance uses **0 V / 0.01 A** to exercise the output path with no
  voltage applied.

## 1. Read-only probe (optional but recommended)

Write a standalone probe under `agent_workspace/scripts/` and run it with
`tool_run_script`. Example:

```python
import serial
port = "COM4"          # the real port
ser = serial.Serial(port, 115200, timeout=1, write_timeout=1)
try:
    ser.write(b"*IDN?\n")
    print(ser.readline().decode("ascii", errors="replace").strip())
finally:
    ser.close()
```

The runner blocks network, subprocesses, secret reads and writes outside
`agent_workspace/`. It does not stop a probe from opening the port.

## 2. Inspect the plan

Both snippets below use only the standard library. They read the backend token
from `LAB_OS_AUTH_TOKEN` or `lab_os/auth-token.json` and send it as
`X-Auth-Token`.

```bash
cd lab_os
./.venv/Scripts/python.exe - <<'PY'
import json, os, urllib.request
token = os.environ.get("LAB_OS_AUTH_TOKEN") or json.load(open("auth-token.json"))["token"]
pid = "profile_REPLACE_ME"
req = urllib.request.Request(
    f"http://127.0.0.1:8000/api/instruments/profiles/{pid}/hil/plan",
    headers={"X-Auth-Token": token, "Accept": "application/json"})
print(json.load(urllib.request.urlopen(req, timeout=30)))
PY
```

Expected: `requires_writes=true`, `requires_output_cycle=true`,
`all_off_command` declared, trial at the default values above.

## 3. Run the armed HIL

In the web chat, the agent's `tool_validate_instrument_hil` shows the plan and
waits for your confirmation; it takes optional `voltage` / `current`. Or call
the API with explicit values:

```bash
cd lab_os
./.venv/Scripts/python.exe - <<'PY'
import json, os, urllib.request
token = os.environ.get("LAB_OS_AUTH_TOKEN") or json.load(open("auth-token.json"))["token"]
pid = "profile_REPLACE_ME"
body = {
    "confirm": True,
    "allow_writes": True,
    "allow_output_on": True,
    "voltage": 0.0,
    "current": 0.01,
    "operator": "human-acceptance",
    "note": "MP711057 0V/0.01A HIL acceptance",
}
req = urllib.request.Request(
    f"http://127.0.0.1:8000/api/instruments/profiles/{pid}/hil",
    data=json.dumps(body).encode(), method="POST",
    headers={"X-Auth-Token": token, "Content-Type": "application/json",
             "Accept": "application/json"})
result = json.load(urllib.request.urlopen(req, timeout=60))
print("status", result["status"])
print("hil", result["hil"])
PY
```

The backend:

1. opens the proposal transport;
2. runs every declared read-only command;
3. reads output state and requires OFF;
4. writes voltage/current at the trial values with output OFF;
5. enables output briefly, reads ON, then sends all-off and reads OFF;
6. sends all-off again in `finally`, even when a phase fails.

## 4. Accept only if all of these are true

- `status == "verified"` and `driver.status == "approved"`
- `driver.execution_allowed == true`
- `driver.hil.passed == true`
- `driver.hil.simulated == false`
- `driver.hil.hardware_contacts > 0`
- `driver.hil.trial == {"voltage": 0.0, "current": 0.01}`
- `driver.hil.write_path_validated == true`
- `driver.hil.output_cycle_validated == true`
- `driver.hil.off_state_verified == true`
- `driver.hil.checks` contains `output_voltage_matches_trial` (measured voltage near the trial)
- `driver.hil.failures == []`
- transcript contains a read-only phase, `OUTP?` ON after enable, `OUTP?` OFF
  after all-off, and a `safety_stop` all-off.

If any item fails, control is not enabled. Read the transcript, correct the
profile commands, then rerun HIL.

## 5. Add the device

A passing HIL auto-approves the driver and enables bounded control (still
`confirm=true` per write). Click **Enable** on the device in the Devices panel and do one manual ON/OFF at 0 V / 0.01 A. Confirm the panel reads OFF
after the stop.

## 6. Record

Paste back `driver.hil` from step 3 and the final profile/driver status. The
operator should also record whether the device's front panel showed output ON
during the cycle and OFF afterwards.
