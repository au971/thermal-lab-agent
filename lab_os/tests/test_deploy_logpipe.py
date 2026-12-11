"""deploy/logpipe.py keeps launchd service logs size-capped."""

import importlib.util
import io
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def load_logpipe():
    spec = importlib.util.spec_from_file_location("logpipe", ROOT / "deploy" / "logpipe.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_log_rotates_at_the_size_cap_and_keeps_five_backups(tmp_path, monkeypatch):
    logpipe = load_logpipe()
    monkeypatch.setattr(logpipe, "MAX_BYTES", 1000)
    lines = "".join(f"line {i:04d} " + "x" * 40 + "\n" for i in range(400))
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(lines.encode())))
    path = tmp_path / "backend.log"
    logpipe.main(str(path))

    files = sorted(p.name for p in tmp_path.iterdir())
    assert files == ["backend.log", "backend.log.1", "backend.log.2", "backend.log.3",
                     "backend.log.4", "backend.log.5"]
    assert all((tmp_path / name).stat().st_size <= 1000 for name in files)
    assert path.read_text(encoding="utf-8").splitlines()[-1].startswith("line 0399 ")


def test_undecodable_bytes_do_not_stop_the_pipe(tmp_path, monkeypatch):
    logpipe = load_logpipe()
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(b"ok\n\xff\xfe bad\nafter\n"), encoding="utf-8"))
    path = tmp_path / "agent.log"
    logpipe.main(str(path))
    assert path.read_text(encoding="utf-8").splitlines() == ["ok", "�� bad", "after"]
