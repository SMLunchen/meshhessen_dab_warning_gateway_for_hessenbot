"""Decoder supervisor: settings validation, command building, USB hotplug detection (D12)."""

from __future__ import annotations

import json
import socket
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "decoder"))

import supervisor  # noqa: E402


def test_settings_are_validated_and_never_reach_a_shell():
    safe = supervisor.validate({"channel": "5c", "gain": "auto", "ppm": "0", "device": ""})
    assert safe == {"channel": "5C", "gain": -1, "ppm": 0, "device": ""}
    hostile = supervisor.validate(
        {"channel": "5C; rm -rf /", "gain": "$(reboot)", "ppm": "9999", "device": "x`id`"}
    )
    assert hostile == {"channel": "5C", "gain": -1, "ppm": 0, "device": ""}
    assert supervisor.validate({"channel": "11D", "gain": 20, "ppm": -3, "device": "00000001"}) == {
        "channel": "11D", "gain": 20, "ppm": -3, "device": "00000001",
    }  # fmt: skip


def test_direct_and_rtl_tcp_command_lines(monkeypatch):
    monkeypatch.delenv("DECODER_INPUT", raising=False)
    monkeypatch.delenv("DECODER_EXTRA_ARGS", raising=False)
    rtl_tcp, welle = supervisor.build_commands({"channel": "5C", "gain": -1, "ppm": 0, "device": ""})
    assert rtl_tcp is None
    assert welle[1:] == ["-c", "5C", "-w", str(supervisor.PORT), "-g", "-1", "-F", "rtl_sdr"]
    # welle-cli has no option for ppm or device selection: rtl_tcp goes in front.
    rtl_tcp, welle = supervisor.build_commands({"channel": "5C", "gain": 12, "ppm": 2, "device": "00000001"})
    assert rtl_tcp[1:] == ["-a", "127.0.0.1", "-p", str(supervisor.RTL_TCP_PORT), "-d", "00000001", "-P", "2"]
    assert welle[-2:] == ["-F", f"rtl_tcp,127.0.0.1:{supervisor.RTL_TCP_PORT}"] and "12" in welle


def test_control_file_overrides_environment(tmp_path, monkeypatch):
    control = tmp_path / "decoder.json"
    control.write_text(json.dumps({"channel": "11D", "gain": 7, "ppm": 0, "device": "", "written_by": "admin"}))
    monkeypatch.setattr(supervisor, "CONTROL_FILE", str(control))
    monkeypatch.setenv("DECODER_CHANNEL", "5C")
    assert supervisor.load_settings()["channel"] == "11D" and supervisor.load_settings()["gain"] == 7
    control.write_text("{broken")
    assert supervisor.load_settings()["channel"] == "5C"  # a damaged file falls back, it does not stop reception


def fake_usb(root: Path, name: str, vendor: str, product: str, devnum: int, serial: str = "00000001") -> None:
    device = root / name
    device.mkdir(parents=True, exist_ok=True)
    for key, value in (("idVendor", vendor), ("idProduct", product), ("busnum", "1"), ("devnum", str(devnum)),
                       ("serial", serial)):  # fmt: skip
        (device / key).write_text(value + "\n")


def test_usb_stick_detection_from_sysfs(tmp_path, monkeypatch):
    monkeypatch.setattr(supervisor, "USB_SYSFS", str(tmp_path))
    monkeypatch.setattr(supervisor, "USB_IDS", "0bda:2838,0bda:2832")
    assert supervisor.usb_devices() == []
    fake_usb(tmp_path, "1-1", "1d6b", "0002", 1)  # a hub is not a stick
    assert supervisor.usb_devices() == []
    fake_usb(tmp_path, "1-1.2", "0bda", "2838", 5)
    assert supervisor.usb_devices() == [("1", "5", "00000001")]
    fake_usb(tmp_path, "1-1.2", "0bda", "2838", 9)  # re-plugged: same port, new device number
    assert supervisor.usb_devices() == [("1", "9", "00000001")]
    monkeypatch.setattr(supervisor, "USB_SYSFS", str(tmp_path / "missing"))
    assert supervisor.usb_devices() is None  # unreadable sysfs: no conclusion


FAKE_WELLE = textwrap.dedent(
    """
    import json, sys
    from http.server import BaseHTTPRequestHandler, HTTPServer
    port, hardware = int(sys.argv[1]), sys.argv[2]
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps({"demodulator": {"snr": 1}, "receiver": {"hardware": {"name": hardware}}}).encode()
            self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers()
            self.wfile.write(body)
        def log_message(self, *a): pass
    HTTPServer(("127.0.0.1", port), H).serve_forever()
    """
)


@pytest.fixture
def fake_receiver(tmp_path, monkeypatch):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    script = tmp_path / "fake_welle.py"
    script.write_text(FAKE_WELLE)
    hardware = {"name": "rtl_sdr, serial 00000001"}
    monkeypatch.setattr(supervisor, "PORT", port)
    monkeypatch.setattr(supervisor, "CONTROL_FILE", str(tmp_path / "decoder.json"))
    monkeypatch.setattr(supervisor, "STATE_FILE", str(tmp_path / "state" / "state.json"))
    monkeypatch.setattr(supervisor, "USB_SYSFS", str(tmp_path / "usb"))
    monkeypatch.setattr(supervisor, "USB_IDS", "0bda:2838")
    monkeypatch.setattr(supervisor, "_stop", False)
    monkeypatch.setattr(
        supervisor, "build_commands", lambda settings: (None, [sys.executable, str(script), str(port), hardware["name"]])
    )
    fake_usb(tmp_path / "usb", "1-1.2", "0bda", "2838", 5)
    return tmp_path, hardware


def run_in_thread() -> tuple[threading.Thread, dict]:
    result: dict = {}
    thread = threading.Thread(target=lambda: result.update(reason=supervisor.run_once()), daemon=True)
    thread.start()
    return thread, result


def test_replugged_stick_restarts_the_receiver_within_seconds(fake_receiver):
    tmp_path, _ = fake_receiver
    thread, result = run_in_thread()
    time.sleep(5)
    assert thread.is_alive()  # running normally
    state = json.loads((tmp_path / "state" / "state.json").read_text())
    assert state["running"] is True and state["responsive"] is True
    fake_usb(tmp_path / "usb", "1-1.2", "0bda", "2838", 9)  # unplugged and plugged in again
    started = time.monotonic()
    thread.join(timeout=15)
    assert result["reason"] == "usb device changed"
    assert time.monotonic() - started < 10  # far below the 120 s target of D12


def test_null_device_is_not_accepted_as_running(fake_receiver):
    _, hardware = fake_receiver
    hardware["name"] = "Null device"
    thread, result = run_in_thread()
    thread.join(timeout=30)
    assert result["reason"] == "welle-cli opened no SDR device (Null device)"


def test_changed_settings_restart_the_receiver(fake_receiver):
    tmp_path, _ = fake_receiver
    thread, result = run_in_thread()
    time.sleep(4)
    (tmp_path / "decoder.json").write_text(json.dumps({"channel": "11D"}))
    thread.join(timeout=15)
    assert result["reason"] == "settings changed"
