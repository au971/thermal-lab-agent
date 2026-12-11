import json
import os
import time

import pytest

import services.script_runner as runner
from services import workspace_files as wf


@pytest.fixture()
def ws(tmp_path):
    root = tmp_path / "agent_workspace"
    for name in ("scripts/results", "exports", "drafts", "plans", "skills", "imports", "logs"):
        (root / name).mkdir(parents=True)
    return root


def manifest(root):
    path = root / wf.MANIFEST_NAME
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def touch(path, age_days=0.0, now=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x", encoding="utf-8")
    stamp = (now or time.time()) - age_days * 86400
    os.utime(path, (stamp, stamp))
    return path


def test_only_tracked_folders_inside_the_workspace_are_recorded(ws, tmp_path):
    kept = wf.record("s1", [
        ws / "exports" / "plot.png",
        "scripts/fit.py",
        ws / "plans" / "p.json",            # plans are never session-owned
        ws / "logs" / "x.log",
        tmp_path / "outside.txt",
        "exports/../plans/p.json",
    ], "script", ws)
    assert kept == ["exports/plot.png", "scripts/fit.py"]
    assert [entry["path"] for entry in manifest(ws)] == kept
    assert {entry["session_id"] for entry in manifest(ws)} == {"s1"}
    assert wf.record("", [ws / "exports" / "a.png"], "script", ws) == []


def test_script_run_records_the_files_it_creates(ws, monkeypatch):
    monkeypatch.setattr(runner, "WORKSPACE", ws)
    monkeypatch.setattr(runner, "SCRIPT_ROOT", ws / "scripts")
    monkeypatch.setattr(runner, "RESULT_ROOT", ws / "scripts" / "results")
    monkeypatch.setattr(runner, "LOG_PATH", ws / "logs" / "scripts.log")
    touch(ws / "exports" / "old.csv")
    (ws / "scripts" / "plot.py").write_text(
        "import os\n"
        "base = os.environ['LAB_OS_AGENT_WORKSPACE']\n"
        "open(os.path.join(base, 'exports', 'new.png'), 'w').write('png')\n"
        "open(os.path.join(base, 'exports', 'old.csv'), 'w').write('overwritten')\n",
        encoding="utf-8")

    result = runner.run_script("plot.py", confirmed=True, session_id="web-7")

    assert result["ok"] is True
    owned = {entry["path"] for entry in manifest(ws) if entry["session_id"] == "web-7"}
    assert "exports/new.png" in owned
    assert f"scripts/results/{result['run_id']}.json" in owned
    assert "exports/old.csv" not in owned          # overwrite keeps the old owner
    assert set(result["created_files"]) == owned


def test_script_run_without_a_session_records_nothing(ws, monkeypatch):
    monkeypatch.setattr(runner, "WORKSPACE", ws)
    monkeypatch.setattr(runner, "SCRIPT_ROOT", ws / "scripts")
    monkeypatch.setattr(runner, "RESULT_ROOT", ws / "scripts" / "results")
    monkeypatch.setattr(runner, "LOG_PATH", ws / "logs" / "scripts.log")
    (ws / "scripts" / "hello.py").write_text("print('hi')\n", encoding="utf-8")
    result = runner.run_script("hello.py", confirmed=True)
    assert result["ok"] is True
    assert "created_files" not in result
    assert manifest(ws) == []


def test_retention_deletes_only_old_files_in_retention_folders(ws):
    now = time.time()
    old = [touch(ws / "exports" / "old.zip", 31, now),
           touch(ws / "scripts" / "results" / "r.json", 40, now),
           touch(ws / "drafts" / "d.txt", 31, now)]
    fresh = touch(ws / "exports" / "fresh.png", 5, now)
    never = [touch(ws / "scripts" / "fit.py", 400, now),
             touch(ws / "plans" / "p.json", 400, now),
             touch(ws / "skills" / "s.json", 400, now),
             touch(ws / "imports" / "i.csv", 400, now),
             touch(ws / "logs" / "l.log", 400, now)]
    wf.record("s1", [old[0], fresh], "script", ws)

    removed = wf.sweep_expired(30, now=now, workspace=ws)

    assert sorted(removed) == ["drafts/d.txt", "exports/old.zip", "scripts/results/r.json"]
    assert not any(path.exists() for path in old)
    assert fresh.exists() and all(path.exists() for path in never)
    assert [entry["path"] for entry in manifest(ws)] == ["exports/fresh.png"]


def test_retention_can_be_turned_off(ws):
    now = time.time()
    path = touch(ws / "exports" / "old.zip", 365, now)
    assert wf.sweep_expired(0, now=now, workspace=ws) == []
    assert path.exists()


def test_retention_days_come_from_config(monkeypatch):
    import config

    monkeypatch.setattr(config, "get", lambda key, default=None: 7 if key == "workspace_retention_days" else default)
    assert wf.retention_days() == 7.0
