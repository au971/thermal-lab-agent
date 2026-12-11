"""The external watchdog makes the lasers safe before the DC supplies."""

from types import SimpleNamespace

import pytest

import power_watchdog


class FakeSerial:
    """A serial port that records writes and answers from a script."""

    opened = []
    replies = {}

    def __init__(self, port, baud=None, **_kw):
        self.port = port
        self.baud = baud
        self.writes = []
        self.is_open = True
        self.break_condition = False
        self._answers = list(FakeSerial.replies.get(port, []))
        FakeSerial.opened.append(self)

    def reset_input_buffer(self):
        pass

    def write(self, data):
        self.writes.append(data)

    def readline(self):
        return (self._answers.pop(0) if self._answers else "").encode()

    def close(self):
        self.is_open = False


def port(device, vid=None, pid=None, description="", hwid=""):
    return SimpleNamespace(device=device, vid=vid, pid=pid, description=description, hwid=hwid)


@pytest.fixture
def ports(monkeypatch):
    FakeSerial.opened = []
    FakeSerial.replies = {}
    attached = []
    monkeypatch.setattr(power_watchdog.serial, "Serial", FakeSerial)
    monkeypatch.setattr(power_watchdog.list_ports, "comports", lambda: attached)
    monkeypatch.setattr(power_watchdog, "get", lambda key, default=None: {"jasper_port": ""}.get(key, default))
    return attached


JASPER_OK = ["FLUENCE,JASPER X0,0,1.0", "0", "CLOSED"]


def test_jasper_shutter_is_closed_and_nothing_else_is_sent(ports):
    ports.append(port("COM7", vid=0x067B, pid=0x23A3))
    FakeSerial.replies["COM7"] = JASPER_OK
    assert power_watchdog.close_jasper_shutter() is True
    (jasper,) = FakeSerial.opened
    assert jasper.writes == [b"*IDN?\n", b":las:shut clos; *STB?\n", b":las:shut?\n"]
    assert not jasper.is_open


def test_jasper_command_is_not_sent_to_a_port_that_is_not_a_jasper(ports, monkeypatch):
    monkeypatch.setattr(power_watchdog, "get",
                        lambda key, default=None: {"jasper_port": "COM3"}.get(key, default))
    FakeSerial.replies["COM3"] = ["OTHER DEVICE"]
    assert power_watchdog.close_jasper_shutter() is False
    (other,) = FakeSerial.opened
    assert other.writes == [b"*IDN?\n"]


def test_jasper_readback_open_is_reported(ports):
    ports.append(port("COM7", vid=0x067B, pid=0x23A3))
    FakeSerial.replies["COM7"] = ["FLUENCE,JASPER X0", "0", "OPEN"]
    assert power_watchdog.close_jasper_shutter() is False


def test_no_laser_ports_is_logged_not_raised(ports):
    assert power_watchdog.close_jasper_shutter() is False
    assert power_watchdog.hold_808_off() is None
    assert FakeSerial.opened == []


def test_808_is_held_off_until_released(ports):
    ports.append(port("COM5", description="Silicon Labs CP210x USB to UART Bridge"))
    held = power_watchdog.hold_808_off()
    assert held.port == "COM5" and held.baud == power_watchdog.LASER_808_BAUD
    assert held.break_condition is True and held.is_open
    # A later cycle keeps the same open port instead of reopening it.
    assert power_watchdog.hold_808_off(held) is held
    assert len(FakeSerial.opened) == 1
    power_watchdog.release_808(held)
    assert not held.is_open


def test_force_all_safe_handles_lasers_before_dc(ports, monkeypatch):
    calls = []
    monkeypatch.setattr(power_watchdog, "close_jasper_shutter", lambda _p: calls.append("jasper"))
    monkeypatch.setattr(power_watchdog, "hold_808_off",
                        lambda held, _p: calls.append("808") or "held")
    monkeypatch.setattr(power_watchdog, "force_off", lambda _p: calls.append("mp"))
    monkeypatch.setattr(power_watchdog, "force_off_spd", lambda _r: calls.append("spd"))
    args = SimpleNamespace(port="COM4", spd_resource="", jasper_port="", laser_port="")
    assert power_watchdog.force_all_safe(args, "COM4", None) == ("COM4", "held")
    assert calls == ["jasper", "808", "mp", "spd"]


def test_watchdog_opens_no_port_while_the_backend_is_alive(ports, monkeypatch):
    ports.append(port("COM5", description="CP2102"))
    ports.append(port("COM7", vid=0x067B, pid=0x23A3))
    monkeypatch.setattr(power_watchdog, "backend_token", lambda: "tok")
    monkeypatch.setattr(power_watchdog, "release_overdue_leases", lambda _t: [])
    monkeypatch.setattr("sys.argv", ["power_watchdog.py"])
    ticks = []

    def sleep(_s):
        ticks.append(1)
        if len(ticks) > 3:
            raise KeyboardInterrupt

    monkeypatch.setattr(power_watchdog.time, "sleep", sleep)
    with pytest.raises(KeyboardInterrupt):
        power_watchdog.main()
    assert FakeSerial.opened == []


def test_808_port_is_handed_back_when_the_backend_returns(ports, monkeypatch):
    ports.append(port("COM5", description="CP2102"))
    tokens = iter(["tok", None, None, None, "tok"])
    monkeypatch.setattr(power_watchdog, "backend_token", lambda: next(tokens))
    monkeypatch.setattr(power_watchdog, "release_overdue_leases", lambda _t: [])
    monkeypatch.setattr(power_watchdog, "close_jasper_shutter", lambda _p: False)
    monkeypatch.setattr(power_watchdog, "force_off", lambda _p: None)
    monkeypatch.setattr(power_watchdog, "force_off_spd", lambda _r: False)
    monkeypatch.setattr("sys.argv", ["power_watchdog.py"])
    states = []

    def sleep(_s):
        held = FakeSerial.opened[0] if FakeSerial.opened else None
        states.append(held is not None and held.is_open and held.break_condition)
        if len(states) > 7:
            raise KeyboardInterrupt

    monkeypatch.setattr(power_watchdog.time, "sleep", sleep)
    with pytest.raises((KeyboardInterrupt, StopIteration)):
        power_watchdog.main()
    (held,) = FakeSerial.opened
    assert True in states          # held off while the backend was down
    assert not held.is_open        # released once it answered again
