"""Active thermal profiles, run history and profile promotion.

Profiles and run history live in the ``thermal_profiles`` and
``thermal_run_history`` tables. Run summaries stay as ``summary.json`` in each
run folder under ``rt.DATA_DIR`` (experiment artifacts, not registry data).
"""

import copy
import datetime
import json
import os
import re
import threading

from sqlalchemy import literal_column, select

import database
from automation.control import runtime as rt
from models import ThermalProfileDB, ThermalRunHistoryDB, utc_now as _utc_now

_PROFILE_CACHE = {"version": 0, "key": None, "profiles": {}}
_PROFILE_CACHE_LOCK = threading.Lock()
RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")
PROFILE_ACTIONS = ("replace", "keep_variant", "discard")


def get_profiles():
    return _load_profiles()


def _active_matching_profiles(profiles, probe_r):
    return [
        profile for profile in profiles.values()
        if _profile_has_fit(profile) and _profile_r_matches(profile, probe_r)
    ]


def _profile_r_matches(profile, probe_r):
    """True when a profile's cold resistance matches the connected heater."""
    try:
        r_profile = float(profile.get("r_cold_ohm"))
        probe = float(probe_r)
    except (TypeError, ValueError):
        return False
    return probe > 0 and abs(r_profile - probe) <= max(0.5, 0.05 * probe)


def _profile_has_fit(profile):
    return bool(
        profile
        and profile.get("valid")
        and profile.get("c_thermal_j_per_k")
        and profile.get("k_loss_w_per_k")
    )


def _profile_rank(profile):
    """Deterministic fallback ranking, used only when the agent did not choose.

    A trusted/human-approved profile wins; otherwise the better fit wins, with
    recency only as the final tie-break. "Newest" alone is not a quality claim.
    """
    try:
        r2 = float(profile.get("fit_r2") or 0.0)
    except (TypeError, ValueError):
        r2 = 0.0
    return (
        bool(profile.get("trusted")),
        r2,
        profile.get("updated_at") or "",
    )


def _choose_warm_profile(profiles, profile_name=None, probe_r=None):
    """Return an active, valid, same-resistance profile.

    An explicit profile is never silently replaced by another one: a missing,
    invalid, or resistance-mismatched selection returns None. Invalid profiles
    are never warm-started. When more than one active profile matches, callers
    must require an explicit agent selection (see _start_control).
    """
    active = {
        name: profile for name, profile in profiles.items()
        if _profile_has_fit(profile)
    }
    if profile_name:
        profile = active.get(profile_name)
        if profile is None or not _profile_r_matches(profile, probe_r):
            return None
        return profile
    if not probe_r:
        return None
    candidates = _active_matching_profiles(active, probe_r)
    return max(candidates, key=_profile_rank) if candidates else None


def _session():
    # Looked up on the module each call so tests can swap the database.
    return database.SessionLocal()


def _cache_key():
    return (id(database.SessionLocal), _PROFILE_CACHE["version"])


def _bump_cache():
    with _PROFILE_CACHE_LOCK:
        _PROFILE_CACHE["version"] += 1
        _PROFILE_CACHE["key"] = None


def all_profiles():
    """Every stored profile (valid or not), in insertion order."""
    with _session() as db:
        rows = db.scalars(select(ThermalProfileDB).order_by(literal_column("rowid")))
        return {row.name: copy.deepcopy(row.data) for row in rows}


def save_profile(profile):
    """Insert or replace one profile, keyed by its ``name``."""
    name = str(profile.get("name") or "").strip()
    if not name:
        raise ValueError("profile name is required")
    data = {**copy.deepcopy(profile), "name": name}
    with _session() as db:
        row = db.get(ThermalProfileDB, name)
        status = "valid" if data.get("valid") else "invalid"
        if row is None:
            db.add(ThermalProfileDB(name=name, status=status, updated_at=_utc_now(), data=data))
        else:
            row.data, row.status, row.updated_at = data, status, _utc_now()
        db.commit()
    _bump_cache()
    return data


def _remove_profiles(names):
    with _session() as db:
        for name in names:
            row = db.get(ThermalProfileDB, name)
            if row is not None:
                db.delete(row)
        db.commit()
    _bump_cache()


def _load_profiles():
    """Load only active valid profiles. Invalid entries are never candidates.

    Cached until the next write because the feasibility/BO pool may ask for the
    same profiles hundreds of times in one campaign step.
    """
    with _PROFILE_CACHE_LOCK:
        if _PROFILE_CACHE["key"] == _cache_key():
            return copy.deepcopy(_PROFILE_CACHE["profiles"])
        key = _cache_key()
    try:
        profiles = all_profiles()
    except Exception as exc:  # noqa: BLE001 - an unreadable registry means no profiles
        print(f"[TempControl] could not read thermal profiles: {exc}")
        return {}
    valid = {name: profile for name, profile in profiles.items() if profile.get("valid")}
    with _PROFILE_CACHE_LOCK:
        if _PROFILE_CACHE["version"] == key[1]:
            _PROFILE_CACHE["key"] = key
            _PROFILE_CACHE["profiles"] = copy.deepcopy(valid)
    return valid


def prune_invalid_profiles():
    """Delete invalid profiles from the active registry (history keeps evidence)."""
    try:
        profiles = all_profiles()
    except Exception:
        return {"pruned": [], "profiles": {}}
    valid = {name: profile for name, profile in profiles.items() if profile.get("valid")}
    pruned = sorted(set(profiles) - set(valid))
    if pruned:
        _remove_profiles(pruned)
        print(f"[TempControl] removed invalid profiles: {', '.join(pruned)}")
    return {"pruned": pruned, "profiles": valid}


def delete_profile(profile_name, reason=None):
    """Delete an active profile; run summaries/history retain the evidence."""
    name = str(profile_name or "").strip()
    if not name:
        raise ValueError("profile_name is required")
    with rt._lock:
        if name not in all_profiles():
            raise ValueError(f"Unknown profile: {name}")
        _remove_profiles([name])
    print(f"[TempControl] profile deleted: {name}" + (f" ({reason})" if reason else ""))
    return {"status": "deleted", "profile_name": name, "profiles": get_profiles()}


HISTORY_LIMIT = 200


def _append_run_history(entry):
    """Record a run's outcome so the agent can learn across rounds.

    This is the "experience" the agent reads before the next run: for a given
    specimen and target, what power actually worked and whether it overshot.
    """
    try:
        with _session() as db:
            db.add(ThermalRunHistoryDB(run_id=entry.get("run_id"), created_at=_utc_now(),
                                       data=copy.deepcopy(dict(entry))))
            db.commit()
    except Exception as e:
        print(f"[TempControl] failed to record run history: {e}")


def _recent_history_rows(db, limit=HISTORY_LIMIT):
    rows = db.scalars(select(ThermalRunHistoryDB).order_by(ThermalRunHistoryDB.id.desc()).limit(limit))
    return list(reversed(list(rows)))


def get_run_history():
    """The newest ``HISTORY_LIMIT`` run records, oldest first."""
    try:
        with _session() as db:
            return [copy.deepcopy(row.data) for row in _recent_history_rows(db)]
    except Exception:
        return []


RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")
PROFILE_ACTIONS = ("replace", "keep_variant", "discard")


def _read_run_summary(run_id):
    text = str(run_id or "").strip()
    if not RUN_ID_RE.fullmatch(text):
        raise ValueError("run_id must be a local run directory name")
    path = os.path.join(rt.DATA_DIR, text, "summary.json")
    if not os.path.isfile(path):
        raise ValueError(f"Unknown temperature run: {text}")
    with open(path, "r", encoding="utf-8") as f:
        summary = json.load(f) or {}
    summary["_summary_path"] = path
    return summary


def _write_run_summary(summary):
    path = summary.pop("_summary_path", None)
    if not path:
        return
    with open(path, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)


def _candidate_fit_valid(summary, candidate):
    """Recompute data-quality validity for an existing run candidate."""
    if summary.get("stop_reason") != "completed":
        return False
    try:
        c = float(candidate.get("c_thermal_j_per_k"))
        k = float(candidate.get("k_loss_w_per_k"))
        r2 = float(candidate.get("fit_r2"))
        rise = float(candidate.get("rise_c"))
        samples = int(candidate.get("samples") or summary.get("samples") or 0)
    except (TypeError, ValueError):
        return False
    return bool(
        1.0 <= c <= 1e7
        and 1e-5 <= k <= 100.0
        and r2 >= 0.75
        and rise >= 10.0
        and samples >= 10
    )


def _candidate_from_summary(summary, require_fit=True):
    candidate = summary.get("profile_candidate") or summary.get("profile")
    if not isinstance(candidate, dict) or not candidate:
        raise ValueError("This run has no profile candidate")
    candidate = copy.deepcopy(candidate)
    if candidate.get("fit_valid") is None:
        candidate["fit_valid"] = _candidate_fit_valid(summary, candidate)
    if require_fit and not candidate.get("fit_valid"):
        raise ValueError("This run's profile fit is not valid; nothing to promote")
    return candidate


def _candidate_consistency(candidate, profiles):
    """At least one same-resistance active profile must be compatible.

    The agent decides whether a new profile is better; this check only rejects
    a fit that describes a completely different specimen.
    """
    has_same_r = False
    for profile in profiles.values():
        if not _profile_r_matches(profile, candidate.get("r_cold_ohm")):
            continue
        has_same_r = True
        if rt._model_consistent(
            candidate.get("c_thermal_j_per_k"),
            candidate.get("k_loss_w_per_k"),
            profile,
        ):
            return True
    return not has_same_r


def _update_run_history_for_profile(run_id, summary, saved, action, reason):
    fields = {
        "run_id": run_id,
        "profile_action": action,
        "profile_saved": saved is not None,
        "profile_active": saved is not None,
        "profile_fit_valid": bool(saved is not None or summary.get("profile_candidate", {}).get("fit_valid")),
        "profile_name": saved.get("name") if saved else None,
        "profile_decision": action,
        "profile_reviewed": True,
        "save_reason": reason,
        "strict_target_reached": bool(summary.get("target_reached")),
        "active_profile_after": saved.get("name") if saved else None,
    }
    if saved is not None:
        fields["valid"] = True
        fields["note"] = (
            f"completed; profile {action} by agent: {reason or 'saved from run'}; "
            f"strict_target_reached={bool(summary.get('target_reached'))}"
        )
    else:
        fields["note"] = f"profile candidate discarded by agent: {reason or 'no reason given'}"

    try:
        with _session() as db:
            for row in reversed(_recent_history_rows(db)):
                entry = row.data or {}
                same_run = entry.get("run_id") == run_id
                same_finish = (
                    not entry.get("run_id")
                    and entry.get("ts") == summary.get("finished_at")
                )
                if same_run or same_finish:
                    row.data = {**entry, **fields}
                    row.run_id = run_id
                    break
            else:
                db.add(ThermalRunHistoryDB(
                    run_id=run_id, created_at=_utc_now(),
                    data={"run_id": run_id, "ts": datetime.datetime.now().isoformat(timespec="seconds"),
                          **fields}))
            db.commit()
    except Exception as e:
        print(f"[TempControl] failed to update run history for profile: {e}")


def promote_profile(run_id, action, target_profile=None, new_name=None, reason=None):
    """Save a run's profile candidate into the active registry.

    The agent decides whether a run is good enough and whether it replaces an
    existing profile or is a distinct variant. Code only validates data quality
    and resistance identity; it deliberately does not impose a target band.
    """
    action = str(action or "").strip()
    if action not in PROFILE_ACTIONS:
        raise ValueError(f"action must be one of {list(PROFILE_ACTIONS)}")
    reason = str(reason or "").strip()
    if action in ("replace", "keep_variant") and not reason:
        raise ValueError("reason is required when saving a profile")

    summary = _read_run_summary(run_id)
    if action != "discard" and summary.get("stop_reason") != "completed":
        raise ValueError("Only a completed run can be promoted to an active profile")
    candidate = _candidate_from_summary(summary, require_fit=(action != "discard"))
    profiles = _load_profiles()
    if action != "discard" and candidate.get("reliable") is False:
        raise ValueError(
            "This run's profile candidate is unreliable for promotion: "
            + ", ".join(candidate.get("quality_flags") or ["unknown quality"])
            + "; discard it or run a cleaner experiment"
        )
    if action == "replace" and candidate.get("disturbance_detected"):
        raise ValueError(
            "A disturbed run must not replace the trusted profile; discard it or keep it as a separate variant"
        )
    if action != "discard" and not _candidate_consistency(candidate, profiles):
        raise ValueError(
            "profile candidate is inconsistent with every active profile at the same cold resistance"
        )

    with rt._lock:
        saved = None
        if action == "replace":
            target = str(target_profile or "").strip()
            if not target:
                raise ValueError("target_profile is required for replace")
            old = profiles.get(target)
            if old is None:
                raise ValueError(
                    f"Unknown target profile: {target}; use keep_variant for a new profile"
                )
            if not _profile_r_matches(old, candidate.get("r_cold_ohm")):
                raise ValueError(
                    f"Target profile '{target}' has a different cold resistance from this run"
                )
            saved = copy.deepcopy(candidate)
            saved["name"] = target
            saved["trusted"] = bool(old.get("trusted"))
            saved["replaces"] = old.get("source_run_id") or old.get("run_id")
        elif action == "keep_variant":
            target = str(new_name or "").strip()
            if not target:
                raise ValueError("new_name is required for keep_variant")
            if target in profiles:
                raise ValueError(
                    f"Profile '{target}' already exists; use replace or choose another name"
                )
            saved = copy.deepcopy(candidate)
            saved["name"] = target
            saved.setdefault("trusted", False)
        else:
            target = None

        if saved is not None:
            saved.update({
                "valid": True,
                "fit_valid": True,
                "active": True,
                "saved_by": "agent",
                "save_reason": reason,
                "source_run_id": run_id,
                "saved_at": datetime.datetime.now().isoformat(timespec="seconds"),
            })
            saved["note"] = f"saved by agent: {reason}"
            try:
                k = float(saved.get("k_loss_w_per_k"))
                ambient = float(saved.get("ambient_c") or summary.get("ambient_c") or 0.0)
                max_power = float(summary.get("max_power_w") or 0.0)
                if k > 0 and max_power > 0:
                    saved["max_steady_c_at_power"] = ambient + max_power / k
            except (TypeError, ValueError):
                pass
            save_profile(saved)

        candidate.update({
            "active": saved is not None,
            "fit_valid": True if saved is not None else candidate.get("fit_valid", False),
            "saved_by_agent": saved is not None,
            "save_reason": reason,
            "profile_decision": action,
            "profile_decision_reason": reason,
            "profile_decided_at": datetime.datetime.now().isoformat(timespec="seconds"),
            "profile_reviewed": True,
            "source_run_id": run_id,
        })
        if saved is not None:
            candidate["name"] = saved["name"]
            candidate["valid"] = True
        summary["profile_candidate"] = candidate
        summary["agent_phase"] = "profile_decision"
        summary["report_finalized"] = False
        if "profile" in summary:
            summary["profile"] = candidate
        _write_run_summary(summary)
        _update_run_history_for_profile(run_id, summary, saved, action, reason)
        if rt._last_result.get("run_id") == run_id:
            rt._last_result["profile_candidate"] = copy.deepcopy(candidate)
            if "profile" in rt._last_result:
                rt._last_result["profile"] = copy.deepcopy(candidate)

    print(f"[TempControl] profile {action} from run {run_id}: "
          f"{saved.get('name') if saved else 'discarded'}")
    return {
        "status": "saved" if saved is not None else "discarded",
        "action": action,
        "profile": saved,
        "profiles": _load_profiles(),
    }


AGENT_CONTROL_MODE = "Agent Control"

