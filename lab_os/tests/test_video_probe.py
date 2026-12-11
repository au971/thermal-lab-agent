import time
from unittest.mock import Mock

import core.video as video


class FakeCapture:
    def __init__(self, opened=True):
        self.opened = opened
        self.released = False

    def isOpened(self):
        return self.opened

    def release(self):
        self.released = True


def _manager(active=None, frame=None, frame_ts=None):
    manager = Mock()
    manager.active_statuses = active or {}
    manager.get_frame.return_value = frame
    manager.get_frame_ts.return_value = frame_ts
    return manager


def test_probe_does_not_open_a_streaming_camera(monkeypatch):
    manager = _manager(active={f"cam{i}": True for i in range(1, 7)})
    calls = []

    def capture(*args, **kwargs):
        calls.append((args, kwargs))
        return FakeCapture()

    monkeypatch.setattr(video.cv2, "VideoCapture", capture)

    connected = video.probe_cameras(manager=manager)

    assert connected == {f"cam{i}": True for i in range(1, 7)}
    assert calls == []


def test_probe_uses_a_fresh_frame_without_opening(monkeypatch):
    manager = _manager(frame=object(), frame_ts=time.time())
    calls = []
    monkeypatch.setattr(
        video.cv2,
        "VideoCapture",
        lambda *args, **kwargs: calls.append((args, kwargs)) or FakeCapture(),
    )

    connected = video.probe_cameras(manager=manager)

    assert connected == {f"cam{i}": True for i in range(1, 7)}
    assert calls == []


def test_probe_opens_only_inactive_cameras(monkeypatch):
    manager = _manager()
    opened = []

    def capture(*args, **kwargs):
        cap = FakeCapture()
        opened.append(cap)
        return cap

    monkeypatch.setattr(video.cv2, "VideoCapture", capture)

    connected = video.probe_cameras(manager=manager)

    assert connected == {f"cam{i}": True for i in range(1, 7)}
    assert len(opened) == 6
    assert all(cap.released for cap in opened)
