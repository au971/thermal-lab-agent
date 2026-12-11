"""Unified explicit stop: campaign, run, target controller and PSU output.

A client stop should not have to know whether the active work is a campaign,
a direct experiment run or a target-controller run. This service finds the
associated campaign from the latest run, stops it, cancels the run and cuts
the output.
"""

from automation import campaigns, controller, loop
from automation.runs import service as experiment_runs


PENDING = {"awaiting_approval", "queued", "running"}


def _loop_io():
    from services.loop_io import LabOsLoopIo  # noqa: PLC0415 - keeps imports lazy
    return LabOsLoopIo(None)


def stop_active(campaign_id=None, run_id=None):
    result = {"campaign": None, "run": None, "target": None, "autonomous": None, "output": None}
    latest = None
    try:
        latest = experiment_runs.get_latest_run()
    except Exception as exc:
        result["run_lookup_error"] = str(exc)

    candidate_campaign = campaign_id
    if not candidate_campaign and latest:
        candidate_campaign = (latest.get("campaign_id")
                              or (latest.get("plan") or {}).get("campaign_id"))
    if candidate_campaign:
        try:
            campaign_state = campaigns.get_campaign(candidate_campaign)
            if campaign_state["status"] in ("draft", "approved", "running", "paused"):
                result["campaign"] = campaigns.stop_campaign(candidate_campaign)["status"]
            else:
                result["campaign"] = campaign_state["status"]
                result["campaign_skipped"] = "already final"
        except Exception as exc:
            result["campaign_error"] = str(exc)

    target_run = run_id
    if not target_run and latest and latest.get("status") in PENDING:
        target_run = latest.get("run_id")
    if target_run:
        try:
            result["run"] = experiment_runs.cancel(target_run)["status"]
        except Exception as exc:
            result["run_error"] = str(exc)

    try:
        if controller.get_status().get("running"):
            result["target"] = controller.stop_control()["status"]
        else:
            result["target"] = "not_running"
    except Exception as exc:
        result["target_error"] = str(exc)

    try:
        io = _loop_io()
        if io.state.get("running"):
            loop.stop(io)
            result["autonomous"] = "stopped"
        else:
            result["autonomous"] = "not_running"
    except Exception as exc:  # noqa: BLE001 - keep stopping the other resources
        result["autonomous_error"] = str(exc)

    try:
        status = controller.get_status()
        channel = status.get("channel") or "CH1"
        result["output"] = "off" if controller.power_ctrl.cut_output(channel) else "unknown"
    except Exception as exc:
        result["output_error"] = str(exc)
    return result
