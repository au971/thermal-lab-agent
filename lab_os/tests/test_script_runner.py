import json

import pytest

import services.script_runner as runner


@pytest.fixture()
def workspace(tmp_path, monkeypatch):
    ws = tmp_path / "agent_workspace"
    scripts = ws / "scripts"
    results = scripts / "results"
    logs = ws / "logs"
    scripts.mkdir(parents=True)
    results.mkdir()
    logs.mkdir()
    monkeypatch.setattr(runner, "WORKSPACE", ws)
    monkeypatch.setattr(runner, "SCRIPT_ROOT", scripts)
    monkeypatch.setattr(runner, "RESULT_ROOT", results)
    monkeypatch.setattr(runner, "LOG_PATH", logs / "scripts.log")
    return ws, scripts


def write_script(scripts, name, source):
    path = scripts / name
    path.write_text(source, encoding="utf-8")
    return path


def test_runs_a_script_and_records_the_result(workspace):
    _, scripts = workspace
    write_script(scripts, "hello.py", "import json\nprint(json.dumps({'answer': 'VOLT?'}))\n")
    result = runner.run_script("hello.py", confirmed=True, operator="test")
    assert result["ok"] is True
    assert result["exit_code"] == 0
    assert '"VOLT?"' in result["stdout"]
    assert result["timed_out"] is False
    assert result["result_path"]
    payload = json.loads(open(result["result_path"], encoding="utf-8").read())
    assert payload["script"] == "hello.py"
    assert payload["operator"] == "test"


def test_script_arguments_are_passed_without_a_shell(workspace):
    _, scripts = workspace
    write_script(scripts, "args.py", "import json, sys\nprint(json.dumps(sys.argv[1:]))\n")
    result = runner.run_script("args.py", args=["--port", "COM9; rm -rf /"],
                                     confirmed=True)
    assert result["ok"] is True
    assert json.loads(result["stdout"]) == ["--port", "COM9; rm -rf /"]


def test_confirmation_is_required(workspace):
    _, scripts = workspace
    write_script(scripts, "hello.py", "print('hi')\n")
    with pytest.raises(runner.ScriptError, match="confirmation"):
        runner.run_script("hello.py", confirmed=False)


def test_path_traversal_and_non_python_paths_are_refused(workspace):
    workspace_path, scripts = workspace
    (workspace_path / "outside.py").write_text("print('no')\n", encoding="utf-8")
    for path in ("../outside.py", "../outside.py", "notes.txt"):
        with pytest.raises(runner.ScriptError):
            runner.resolve_script(path)
    write_script(scripts, "notes.txt", "not python")
    with pytest.raises(runner.ScriptError, match=".py"):
        runner.resolve_script("notes.txt")


def test_credential_references_are_refused(workspace):
    _, scripts = workspace
    for name, body in (
        ("secret.py", "print(open('auth-token.json').read())\n"),
        ("config.py", "print(open('../../config.local.json').read())\n"),
        ("dotenv.py", "print(open('.env').read())\n"),
    ):
        write_script(scripts, name, body)
        with pytest.raises(runner.ScriptError, match="protected path"):
            runner.run_script(name, confirmed=True)


def test_credential_files_are_blocked_at_runtime(workspace):
    _, scripts = workspace
    # The name is assembled at runtime, so only the audit hook can catch it.
    write_script(scripts, "dynamic.py", (
        "import os\n"
        "name = 'config' + '.local.json'\n"
        "path = os.path.join(os.environ['LAB_OS_AGENT_WORKSPACE'], name)\n"
        "open(path).read()\n"
    ))
    result = runner.run_script("dynamic.py", confirmed=True)
    assert result["ok"] is False
    assert "may not open credential files" in result["stderr"]


def test_subprocesses_are_allowed(workspace):
    _, scripts = workspace
    write_script(scripts, "child.py", (
        "import subprocess, sys\n"
        "out = subprocess.run([sys.executable, '-c', 'print(41 + 1)'],\n"
        "                     capture_output=True, text=True, check=True)\n"
        "print(out.stdout.strip())\n"
    ))
    result = runner.run_script("child.py", confirmed=True)
    assert result["ok"] is True, result
    assert "42" in result["stdout"]


def test_writes_outside_the_workspace_are_blocked_at_runtime(workspace, tmp_path):
    _, scripts = workspace
    outside = tmp_path / "escaped.txt"
    write_script(scripts, "escape.py",
                f"open({str(outside)!r}, 'w').write('nope')\n")
    result = runner.run_script("escape.py", confirmed=True)
    assert result["ok"] is False
    assert "may only write under agent_workspace" in result["stderr"]
    assert not outside.exists()


def test_network_access_is_allowed(workspace):
    _, scripts = workspace
    write_script(scripts, "net.py", (
        "import socket\n"
        "server = socket.socket()\n"
        "server.bind(('127.0.0.1', 0))\n"
        "server.listen(1)\n"
        "client = socket.create_connection(server.getsockname(), timeout=2)\n"
        "client.close(); server.close()\n"
        "print('connected')\n"
    ))
    result = runner.run_script("net.py", confirmed=True)
    assert result["ok"] is True, result
    assert "connected" in result["stdout"]


def test_timeout_is_reported(workspace):
    _, scripts = workspace
    write_script(scripts, "slow.py", "import time\ntime.sleep(3)\n")
    result = runner.run_script("slow.py", timeout_sec=1, confirmed=True)
    assert result["ok"] is False
    assert result["timed_out"] is True
    assert "timed out" in result["error"]


def test_listing_skips_results(workspace):
    _, scripts = workspace
    write_script(scripts, "one.py", "print(1)\n")
    (scripts / "results" / "old.json").write_text("{}", encoding="utf-8")
    names = [item["path"] for item in runner.list_scripts()]
    assert names == ["one.py"]


def test_workspace_directory_and_unlink_operations_work(workspace):
    _, scripts = workspace
    write_script(scripts, "dirs.py", (
        "import os\n"
        "d = os.path.join(os.environ['LAB_OS_AGENT_WORKSPACE'], '.cache', 'script-test')\n"
        "os.makedirs(d, exist_ok=True)\n"
        "p = os.path.join(d, 'x.txt')\n"
        "open(p, 'w').write('x')\n"
        "os.unlink(p)\n"
        "print('ok')\n"
    ))
    result = runner.run_script("dirs.py", confirmed=True)
    assert result["ok"] is True, result
    assert "ok" in result["stdout"]


def test_env_path_reference_is_still_refused(workspace):
    _, scripts = workspace
    write_script(scripts, "envfile.py", "open('.env').read()\n")
    with pytest.raises(runner.ScriptError, match=r"\.env"):
        runner.run_script("envfile.py", confirmed=True)


def test_child_env_keeps_temp_and_matplotlib_inside_the_workspace(workspace):
    ws, _ = workspace
    env = runner._child_env()
    assert env["TEMP"].startswith(str(ws))
    assert env["TMP"].startswith(str(ws))
    assert env["MPLCONFIGDIR"].startswith(str(ws))


def test_deleting_outside_the_workspace_is_blocked(workspace, tmp_path):
    _, scripts = workspace
    target = tmp_path / "keep.txt"
    target.write_text("keep", encoding="utf-8")
    write_script(scripts, "delete.py", f"import os\nos.remove({str(target)!r})\n")
    result = runner.run_script("delete.py", confirmed=True)
    assert result["ok"] is False
    assert "may only change paths under agent_workspace" in result["stderr"]
    assert target.exists()
