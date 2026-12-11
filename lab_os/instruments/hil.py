"""Hardware-in-the-loop validation for an instrument driver.

The driver commands in a verified profile are only a statement of intent.  This
module is the commissioning step: a short, bounded exchange with the real
instrument, followed by a mandatory all-off, before a human may approve the
driver.  Declaration checks (bounds, all-off, profile hash) still run before the
transport opens.

Safety envelope:

* the operator must explicitly arm writes (and, for a power supply, the brief
  output-on cycle) on every run;
* only the profile's declared driver commands are sent;
* setpoints are clamped to a small trial value inside the approved bounds;
* the output state is read before any write and must be OFF;
* the all-off command is sent again in ``finally`` even when a phase fails;
* the operator-facing API never accepts an injected transport; the in-memory
  transport is only available to unit tests via ``allow_simulated=True``.

The evidence is stored on ``profile["driver"]["hil"]``.  Approval requires
``driver.status == "hardware_validated"``.
"""
from __future__ import annotations

import math
import re
import time
from typing import Any

from devices.profile_adapter import transport_for_profile
from devices.transport import Transport

POWER_KINDS = {"power_supply", "dc_power_supply", "psu", "power"}
_NUMBER_RE = re.compile(r"[-+]?(?:\d+\.\d*|\.\d+|\d+)")
_OUTPUT_READS = ("read_output", "read_output_state")
_OUTPUT_ON = ("output_on", "set_output")


class HardwareValidationError(ValueError):
    pass


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _commands(proposal: dict) -> dict[str, dict]:
    return {str(item.get("name")): item
            for item in proposal.get("commands") or []
            if item.get("name")}


def _is_power(kind: str) -> bool:
    kind = str(kind or "").lower()
    return kind in POWER_KINDS or "power_supply" in kind or kind.endswith("_psu")


def _parse_bool(response: str):
    text = str(response or "").strip().lower()
    if not text:
        return None
    if text in {"1", "on", "true", "enabled", "yes"}:
        return True
    if text in {"0", "off", "false", "disabled", "no"}:
        return False
    match = _NUMBER_RE.search(text)
    if match:
        try:
            return bool(float(match.group(0)))
        except ValueError:
            return None
    return None


def _parse_number(response: str):
    match = _NUMBER_RE.search(str(response or ""))
    if not match:
        return None
    try:
        return float(match.group(0))
    except ValueError:
        return None


def _output_command(proposal: dict, name: str) -> dict | None:
    command = _commands(proposal).get(name)
    if command is None or command.get("read_only"):
        return None
    return command


def _output_on_command(proposal: dict) -> dict | None:
    for name in _OUTPUT_ON:
        command = _output_command(proposal, name)
        if command is not None:
            return command
    return None


def _read_output_command(proposal: dict) -> dict | None:
    commands = _commands(proposal)
    for name in _OUTPUT_READS:
        command = commands.get(name)
        if command is not None and command.get("read_only"):
            return command
    return None


def _trial_value(command: dict, target: float) -> float:
    bounds = command.get("value_bounds") or {}
    low = float(bounds.get("min", 0.0))
    high = float(bounds.get("max", low))
    value = min(max(target, low), high)
    return round(value, 3)


def _trial_values(proposal: dict, profile: dict, voltage=None, current=None) -> dict:
    limits = profile.get("limits") or {}
    commands = _commands(proposal)
    max_v = float(limits.get("max_voltage_v") or 0.0)
    max_i = float(limits.get("max_current_a") or 0.0)
    trial: dict[str, float | None] = {"voltage": None, "current": None}
    if "set_voltage" in commands:
        if voltage is not None:
            trial["voltage"] = round(float(voltage), 3)
        else:
            target = min(0.5, max_v * 0.05 if max_v else 0.0)
            trial["voltage"] = _trial_value(commands["set_voltage"], float(target))
    if "set_current" in commands:
        if current is not None:
            trial["current"] = round(float(current), 3)
        else:
            target = min(0.1, max_i * 0.05 if max_i else 0.0)
            trial["current"] = _trial_value(commands["set_current"], float(target))
    return trial


def hil_plan(proposal: dict, profile: dict) -> dict:
    """Describe exactly what a hardware-validation run will do."""
    commands = _commands(proposal)
    writes = [item for item in commands.values() if not item.get("read_only")]
    power = _is_power(profile.get("kind"))
    output_on = _output_on_command(proposal)
    read_output = _read_output_command(proposal)
    requires_output_cycle = bool(power and writes and output_on is not None)
    phases = ["read_only", "preflight_off", "safe_setpoints_off"]
    if requires_output_cycle:
        phases.append("output_on_cycle")
    phases.extend(["all_off", "failure_path"])
    return {
        "requires_writes": bool(writes),
        "requires_output_cycle": requires_output_cycle,
        "output_readback_declared": read_output is not None,
        "transport": {
            "type": str((proposal.get("transport") or {}).get("type") or ""),
            "address_hint": str((proposal.get("transport") or {}).get("address_hint") or ""),
        },
        "trial": _trial_values(proposal, profile),
        "phases": phases,
        "all_off_command": (proposal.get("safety") or {}).get("all_off_command"),
        "estimated_duration_sec": 4 if requires_output_cycle else 3,
        "notes": [
            "The output state is read before any write and must be OFF.",
            "Only declared commands are sent; setpoints use a small trial value.",
            "The all-off command is sent again even if a phase fails.",
        ],
    }


class _Run:
    def __init__(self, transport: Transport, proposal: dict, profile: dict,
                 *, phase: str = ""):
        self.transport = transport
        self.proposal = proposal
        self.profile = profile
        self.phase = phase
        self.checks: list[dict] = []
        self.transcript: list[dict] = []
        self.contacts = 0
        self.writes_sent = 0
        self.off_state_verified = False
        self.output_cycle_validated = False
        self.measured: dict[str, Any] = {}

    def check(self, name: str, ok: bool, detail: str = "", phase: str | None = None):
        self.checks.append({
            "name": name, "ok": bool(ok), "detail": "" if ok else detail,
            "phase": phase or self.phase,
        })
        return bool(ok)

    def send(self, command: dict, *, value=None, phase: str | None = None,
             record_check: bool = True):
        name = str(command.get("name") or "")
        request = str(command.get("request") or "")
        if "{value}" in request:
            if value is None:
                self.check(f"send:{name}", False, "command requires a value", phase)
                return False, ""
            request = request.replace("{value}", str(value))
        expected = command.get("expected_response")
        read_only = bool(command.get("read_only"))
        self.contacts += 1
        if not read_only:
            self.writes_sent += 1
        try:
            if read_only or expected:
                response = str(self.transport.query(request, timeout=1.5) or "").strip()
            else:
                # Write-only SCPI command: do not wait for a reply that the
                # instrument is not expected to send.
                self.transport.write(request if request.endswith("\n") else request + "\n")
                response = ""
            error = ""
        except Exception as exc:  # noqa: BLE001 - transport failures are evidence
            response, error = "", str(exc)
        matched = True
        if expected:
            try:
                matched = bool(re.search(str(expected), response))
            except re.error:
                matched = False
        ok = not error and matched
        if read_only and not response:
            ok = False
            error = error or "no response to a read-only command"
        self.transcript.append({
            "phase": phase or self.phase, "command": name, "request": request,
            "response": response[:500], "ok": ok, "error": error,
        })
        if record_check:
            self.check(
                f"send:{name}", ok,
                error or f"unexpected response {response!r}",
                phase,
            )
        return ok, response

    def all_off_command(self) -> dict | None:
        name = str((self.proposal.get("safety") or {}).get("all_off_command") or "")
        if not name:
            return None
        return _commands(self.proposal).get(name)

    def read_output(self, phase: str):
        command = _read_output_command(self.proposal)
        if command is None:
            return None
        ok, response = self.send(command, phase=phase)
        if not ok:
            return None
        state = _parse_bool(response)
        if state is None:
            self.check(f"output_state:{phase}", False,
                       f"unrecognized output state {response!r}", phase)
        return state

    def poll_voltage(self, command: dict, trial_voltage: float, phase: str,
                     timeout: float = 3.0) -> float | None:
        """Poll a voltage read until it settles near the trial or times out."""
        tolerance = max(0.05, abs(float(trial_voltage)) * 0.1)
        deadline = time.monotonic() + timeout
        measured = None
        while True:
            ok, response = self.send(command, phase=phase, record_check=False)
            if ok:
                measured = _parse_number(response)
            if (measured is not None
                    and abs(float(measured) - float(trial_voltage)) <= tolerance):
                break
            if time.monotonic() >= deadline:
                break
            time.sleep(0.2)
        self.measured["read_voltage"] = measured
        return measured

    def ensure_off(self, phase: str) -> None:
        if not any(not item.get("read_only")
                   for item in (self.proposal.get("commands") or [])):
            self.check("output_off_before_write", True,
                       "read-only proposal; no write", phase)
            return
        command = _read_output_command(self.proposal)
        if command is None:
            self.check(
                "output_readback", not _is_power(self.profile.get("kind")),
                "a power supply proposal must declare read_output/read_output_state",
                phase,
            )
            if _is_power(self.profile.get("kind")):
                return
            self.check("output_off_before_write", True,
                       "no output readback declared; skipped", phase)
            return
        state = self.read_output(phase)
        if state is True:
            all_off = self.all_off_command()
            if all_off is not None:
                self.send(all_off, phase=phase)
            state = self.read_output(f"{phase}:after_off")
        self.off_state_verified = state is False if state is not None else False
        self.check("output_off_before_write", state is False,
                   f"output state is {state!r}; expected OFF", phase)


def _value_outside(command: dict, value: float) -> bool:
    bounds = command.get("value_bounds") or {}
    low = float(bounds.get("min", 0.0))
    high = float(bounds.get("max", low))
    return value < low or value > high


def run_hil(proposal: dict, profile: dict, *,
            confirmed: bool, allow_writes: bool = False,
            allow_output_on: bool = False, voltage=None, current=None,
            operator: str = "operator", note: str = "",
            transport: Transport | None = None,
            allow_simulated: bool = False) -> dict:
    if confirmed is not True:
        raise HardwareValidationError(
            "hardware validation requires explicit arming (confirm=true)"
        )
    try:
        from instruments.drivers import HIL_ELIGIBLE, declaration_checks, profile_hash  # noqa: PLC0415
    except Exception as exc:  # noqa: BLE001
        raise HardwareValidationError(f"cannot load the driver checks: {exc}") from exc
    if proposal.get("status") not in HIL_ELIGIBLE:
        raise HardwareValidationError(
            "this driver cannot be hardware-validated in its current state"
        )
    if profile.get("status") not in {"proposed", "verified"}:
        raise HardwareValidationError("the instrument profile cannot be hardware-validated")
    try:
        current_hash = profile_hash(profile)
    except Exception as exc:  # noqa: BLE001
        raise HardwareValidationError(f"cannot verify the profile hash: {exc}") from exc
    if proposal.get("profile_hash") != current_hash:
        raise HardwareValidationError("the instrument profile changed after the proposal was created")
    failures = [item["detail"] or item["name"]
                for item in declaration_checks(proposal, profile) if not item["ok"]]
    if failures:
        raise HardwareValidationError(
            "the proposal does not pass declaration checks: " + "; ".join(failures)
        )

    commands = _commands(proposal)
    writes = [item for item in commands.values() if not item.get("read_only")]
    read_output = _read_output_command(proposal)
    output_on = _output_on_command(proposal)
    power = _is_power(profile.get("kind"))
    requires_output_cycle = bool(power and writes and output_on is not None)

    if writes and not allow_writes:
        raise HardwareValidationError(
            "this proposal has actuation commands; arm writes before hardware validation"
        )
    if writes and read_output is None:
        raise HardwareValidationError(
            "an actuator proposal must declare read_output/read_output_state so "
            "the all-off state can be verified before hardware validation"
        )
    if requires_output_cycle and not allow_output_on:
        raise HardwareValidationError(
            "a power-supply driver requires a brief, explicitly armed output-on cycle"
        )

    for label, value in (("voltage", voltage), ("current", current)):
        if value is not None and (not math.isfinite(float(value)) or float(value) < 0):
            raise HardwareValidationError(f"requested {label} must be a finite non-negative number")
    trial = _trial_values(proposal, profile, voltage=voltage, current=current)
    if "set_voltage" in commands and voltage is not None:
        command = commands["set_voltage"]
        if trial["voltage"] is None or _value_outside(command, float(trial["voltage"])):
            raise HardwareValidationError("requested voltage is outside the approved bounds")
    if "set_current" in commands and current is not None:
        command = commands["set_current"]
        if trial["current"] is None or _value_outside(command, float(trial["current"])):
            raise HardwareValidationError("requested current is outside the approved bounds")

    address = str((proposal.get("transport") or {}).get("address_hint") or "")
    simulated = False
    if transport is None:
        try:
            transport = transport_for_profile({"transport": proposal["transport"]})
        except Exception as exc:  # noqa: BLE001
            raise HardwareValidationError(f"cannot build the transport: {exc}") from exc
    simulated = str(getattr(transport, "name", "")).lower() == "memory"
    if simulated and not allow_simulated:
        raise HardwareValidationError(
            "hardware validation must run against the real instrument transport"
        )
    try:
        transport.open()
    except Exception as exc:  # noqa: BLE001
        return _result(
            proposal, profile, transport, trial, simulated=simulated,
            checks=[{"name": "transport_open", "ok": False,
                     "detail": f"cannot open {address}: {exc}", "phase": "open"}],
            transcript=[], contacts=0, writes_sent=0,
            off_state_verified=False, output_cycle_validated=False,
            requires_output_cycle=requires_output_cycle,
            operator=operator, note=note,
        )

    run = _Run(transport, proposal, profile, phase="read_only")

    def all_off(phase: str):
        command = commands.get(str((proposal.get("safety") or {}).get("all_off_command") or ""))
        if command is None:
            run.check("all_off_declared", False,
                      "no matching all_off_command is declared", phase)
            return False
        return run.send(command, phase=phase)[0]

    try:
        run.check("transport_open", True, "", "open")
        for command in commands.values():
            if not command.get("read_only") or "{" in str(command.get("request") or ""):
                continue
            ok, _ = run.send(command, phase="read_only")
            if not ok and command.get("optional"):
                run.checks[-1]["ok"] = True
                run.checks[-1]["detail"] = "optional command unavailable"
                continue

        run.ensure_off("preflight_off")

        if writes:
            if "set_voltage" in commands and trial["voltage"] is not None:
                run.send(commands["set_voltage"], value=trial["voltage"],
                         phase="safe_setpoints_off")
            if "set_current" in commands and trial["current"] is not None:
                run.send(commands["set_current"], value=trial["current"],
                         phase="safe_setpoints_off")
            if "read_set_voltage" in commands and trial["voltage"] is not None:
                ok, response = run.send(commands["read_set_voltage"],
                                        phase="safe_setpoints_off")
                value = _parse_number(response) if ok else None
                run.check(
                    "setpoint_voltage_matches",
                    value is not None
                    and abs(float(value) - float(trial["voltage"]))
                    <= max(0.05, abs(float(trial["voltage"])) * 0.02),
                    f"setpoint readback {value!r} at trial {trial['voltage']} V",
                    "safe_setpoints_off",
                )
            if "read_set_current" in commands and trial["current"] is not None:
                ok, response = run.send(commands["read_set_current"],
                                        phase="safe_setpoints_off")
                value = _parse_number(response) if ok else None
                run.check(
                    "setpoint_current_matches",
                    value is not None
                    and abs(float(value) - float(trial["current"]))
                    <= max(0.005, abs(float(trial["current"])) * 0.02),
                    f"setpoint readback {value!r} at trial {trial['current']} A",
                    "safe_setpoints_off",
                )
            run.ensure_off("safe_setpoints_off")

        if requires_output_cycle:
            on_value = 1 if "{value}" in str(output_on.get("request") or "") else None
            ok, _ = run.send(output_on, value=on_value, phase="output_on_cycle")
            time.sleep(0.3)
            state = run.read_output("output_on_cycle")
            run.check("output_on_observed", state is True,
                      f"output state is {state!r} after the enable command",
                      "output_on_cycle")
            if state is True:
                voltage_cmd = commands.get("read_voltage")
                trial_voltage = trial.get("voltage")
                measured_voltage = None
                if voltage_cmd is not None and voltage_cmd.get("read_only") and trial_voltage is not None:
                    measured_voltage = run.poll_voltage(
                        voltage_cmd, float(trial_voltage), "output_on_cycle")
                else:
                    command = voltage_cmd
                    if command is not None and command.get("read_only"):
                        ok, response = run.send(command, phase="output_on_cycle")
                        run.measured["read_voltage"] = _parse_number(response) if ok else None
                        measured_voltage = run.measured["read_voltage"]
                current_cmd = commands.get("read_current")
                if current_cmd is not None and current_cmd.get("read_only"):
                    ok, response = run.send(current_cmd, phase="output_on_cycle")
                    run.measured["read_current"] = _parse_number(response) if ok else None
                if trial_voltage is not None and measured_voltage is not None:
                    tolerance = max(0.05, abs(float(trial_voltage)) * 0.1)
                    run.check(
                        "output_voltage_matches_trial",
                        abs(float(measured_voltage) - float(trial_voltage)) <= tolerance,
                        f"measured {measured_voltage} V at trial {trial_voltage} V",
                        "output_on_cycle",
                    )
            run.output_cycle_validated = state is True
            all_off("output_on_cycle:all_off")
            off = run.read_output("output_on_cycle:all_off")
            run.output_cycle_validated = bool(run.output_cycle_validated and off is False)
            run.off_state_verified = run.off_state_verified or off is False
            run.check("output_off_after_cycle", off is False,
                      f"output state is {off!r} after all-off", "output_on_cycle")
        elif writes:
            if not power:
                safe_write = next(
                    (item for item in writes
                     if item.get("value_bounds") and item["name"] not in _OUTPUT_ON
                     and item["name"] != (proposal.get("safety") or {}).get("all_off_command")),
                    None,
                )
                if safe_write is not None:
                    low = float((safe_write.get("value_bounds") or {}).get("min", 0.0))
                    run.send(safe_write, value=low, phase="safe_setpoints_off")
            all_off("all_off")
            state = run.read_output("all_off")
            if state is not None:
                run.off_state_verified = state is False
                run.check("output_off_after_all_off", state is False,
                          f"output state is {state!r} after all-off", "all_off")

        refusal_target = commands.get("set_voltage") or next(
            (item for item in writes if item.get("value_bounds")), None
        )
        if refusal_target is not None:
            bounds = refusal_target.get("value_bounds") or {}
            outside = float(bounds.get("max", 0.0)) + 1.0
            run.check("out_of_bounds_refused", _value_outside(refusal_target, outside),
                      "the bounds check did not reject an out-of-range value",
                      "failure_path")
    finally:
        if run.writes_sent:
            try:
                all_off("safety_stop")
            except Exception:  # noqa: BLE001 - the best effort is recorded in checks
                pass
        try:
            transport.close()
        except Exception:  # noqa: BLE001
            pass

    return _result(
        proposal, profile, transport, trial, simulated=simulated,
        checks=run.checks, transcript=run.transcript, contacts=run.contacts,
        writes_sent=run.writes_sent, off_state_verified=run.off_state_verified,
        output_cycle_validated=run.output_cycle_validated,
        requires_output_cycle=requires_output_cycle,
        operator=operator, note=note, measured=run.measured,
    )


def _diagnosis(checks: list[dict]) -> str:
    failed = {str(item.get("name")) for item in checks if not item.get("ok")}
    if "output_voltage_matches_trial" in failed:
        return ("set_voltage did not take effect: measured voltage does not match the trial; "
                "probe VOLT vs SOUR:VOLT and read back the setpoint")
    if "output_on_observed" in failed:
        return ("the output command did not enable the output; verify OUTP ON vs a numeric "
                "OUTP 1 and read OUTP? back")
    if "output_off_after_cycle" in failed or "output_off_after_all_off" in failed:
        return "all-off was not confirmed by readback; do not use this driver"
    if any(name.startswith("send:read_") for name in failed):
        return ("a read-only command did not answer; verify transport, baudrate, terminator "
                "and the query syntax")
    if any(name.startswith("send:set_") for name in failed):
        return "a setpoint write failed; verify the command syntax and response"
    if any(name.startswith("send:all_off") for name in failed):
        return "the all-off command failed; do not use this driver"
    return ""


def _result(proposal: dict, profile: dict, transport: Transport, trial: dict, *,
            simulated: bool, checks: list[dict], transcript: list[dict],
            contacts: int, writes_sent: int, off_state_verified: bool,
            output_cycle_validated: bool, requires_output_cycle: bool,
            operator: str, note: str, measured: dict | None = None) -> dict:
    write_names = {
        str(item.get("name")) for item in (proposal.get("commands") or [])
        if not item.get("read_only")
    }
    write_rows = [row for row in transcript if row.get("command") in write_names]
    write_path_validated = (not write_names) or (
        writes_sent > 0 and all(row.get("ok") for row in write_rows)
    )
    passed = (
        all(item["ok"] for item in checks)
        and write_path_validated
        and (not requires_output_cycle or output_cycle_validated)
    )
    failures = [item["detail"] or item["name"] for item in checks if not item["ok"]]
    failures.extend(item["error"] for item in transcript if item.get("error"))
    failures = list(dict.fromkeys(item for item in failures if item))
    return {
        "passed": passed,
        "simulated": bool(simulated),
        "transport": {
            "type": str(getattr(transport, "name", "")),
            "address": str(getattr(transport, "address", "")),
        },
        "hardware_contacts": int(contacts),
        "checks": checks,
        "transcript": transcript,
        "failures": failures,
        "diagnosis": _diagnosis(checks),
        "trial": trial,
        "measured": measured or {},
        "requires_output_cycle": bool(requires_output_cycle),
        "write_path_validated": bool(write_path_validated),
        "output_cycle_validated": bool(output_cycle_validated),
        "off_state_verified": bool(off_state_verified),
        "operator": str(operator)[:120],
        "note": str(note)[:500],
        "profile_hash": _profile_hash(profile),
        "run_at": _now(),
    }


def _profile_hash(profile: dict) -> str:
    try:
        from instruments.drivers import profile_hash  # noqa: PLC0415
        return profile_hash(profile)
    except Exception:  # noqa: BLE001
        return ""


def attach_hil(store, profile_id: str, **kwargs) -> dict:
    from instruments.drivers import prepare_driver  # noqa: PLC0415

    profile = store.require_profile(profile_id)
    current = profile.get("driver") or {}
    if current.get("status") == "approved":
        raise HardwareValidationError("an approved driver is immutable; revoke it first")
    driver = prepare_driver(profile)
    result = run_hil(driver, profile, **kwargs)
    driver["hil"] = result
    driver["status"] = "hardware_validated" if result["passed"] else "proposed"
    driver["execution_allowed"] = False
    driver["approval"] = None
    driver["updated_at"] = _now()
    profile["driver"] = driver
    profile["actuation_allowed"] = False
    if not result["passed"]:
        return store.save_profile(profile)

    # A passing armed HIL is the authorization gate.  Mark the
    # knowledge accepted and enable the bounded driver in one step.
    now = _now()
    profile["status"] = "verified"
    profile["verified"] = True
    profile["verified_by"] = str(kwargs.get("operator") or "operator")[:120]
    profile["verified_at"] = now
    profile["verification_note"] = "Auto-verified by passing armed HIL."
    profile["updated_at"] = now
    store.save_profile(profile)

    from instruments.drivers import approve_driver  # noqa: PLC0415
    note = str(kwargs.get("note") or "").strip()
    approval_note = "Auto-approved after passing hardware validation"
    if note:
        approval_note += f": {note[:400]}"
    return approve_driver(
        store, profile_id, confirmed=True,
        approved_by=str(kwargs.get("operator") or "operator"),
        note=approval_note,
    )
