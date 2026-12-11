from types import SimpleNamespace
from unittest.mock import Mock

from automation import stop


def _no_loop(monkeypatch, running=False):
    engine = Mock()
    monkeypatch.setattr(stop, "loop", engine)
    monkeypatch.setattr(
        stop, "_loop_io",
        lambda: SimpleNamespace(state={"running": running}),
    )
    return engine


def test_stop_active_stops_campaign_run_target_and_output(monkeypatch):
    campaigns = Mock()
    campaigns.get_campaign.return_value = {"status": "running"}
    campaigns.stop_campaign.return_value = {"campaign_id": "campaign-1", "status": "stopped"}
    runs = Mock()
    runs.get_latest_run.return_value = {
        "run_id": "run-1", "status": "running", "campaign_id": "campaign-1",
    }
    runs.cancel.return_value = {"run_id": "run-1", "status": "cancelled"}
    controller = Mock()
    controller.stop_control.return_value = {"status": "stopping"}
    controller.get_status.return_value = {"running": True, "channel": "CH1"}
    controller.power_ctrl = SimpleNamespace(cut_output=Mock(return_value=True))

    monkeypatch.setattr(stop, "campaigns", campaigns)
    monkeypatch.setattr(stop, "experiment_runs", runs)
    monkeypatch.setattr(stop, "controller", controller)
    _no_loop(monkeypatch)

    result = stop.stop_active()

    campaigns.stop_campaign.assert_called_once_with("campaign-1")
    runs.cancel.assert_called_once_with("run-1")
    controller.stop_control.assert_called_once()
    controller.power_ctrl.cut_output.assert_called_once_with("CH1")
    assert result == {
        "campaign": "stopped", "run": "cancelled", "target": "stopping",
        "autonomous": "not_running", "output": "off",
    }


def test_stop_active_accepts_an_explicit_campaign_and_run(monkeypatch):
    campaigns = Mock()
    campaigns.get_campaign.return_value = {"status": "running"}
    campaigns.stop_campaign.return_value = {"status": "stopped"}
    runs = Mock()
    runs.get_latest_run.return_value = None
    runs.cancel.return_value = {"status": "cancelled"}
    controller = Mock()
    controller.stop_control.return_value = {"status": "not_running"}
    controller.get_status.return_value = {"running": True, "channel": "CH2"}
    controller.power_ctrl = SimpleNamespace(cut_output=Mock(return_value=True))

    monkeypatch.setattr(stop, "campaigns", campaigns)
    monkeypatch.setattr(stop, "experiment_runs", runs)
    monkeypatch.setattr(stop, "controller", controller)
    engine = _no_loop(monkeypatch, running=True)

    result = stop.stop_active(campaign_id="campaign-9", run_id="run-9")

    campaigns.stop_campaign.assert_called_once_with("campaign-9")
    runs.cancel.assert_called_once_with("run-9")
    engine.stop.assert_called_once()
    assert result["output"] == "off"
    assert result["autonomous"] == "stopped"
