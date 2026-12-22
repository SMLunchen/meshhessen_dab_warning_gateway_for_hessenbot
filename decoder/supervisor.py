#!/usr/bin/env python3
"""Supervisor for welle-cli inside the decoder container.

A Docker health check only reports; it does not restart anything. This
supervisor therefore owns the life cycle of the receiver process:

* starts welle-cli (and, when a device serial or a ppm correction is set, an
  ``rtl_tcp`` in front of it, because welle-cli has no option for either),
* restarts it when it exits, when its web interface stops answering, or when
  the settings in the control file change,
* watches the USB bus (sysfs) for the stick: without a stick the receiver is
  not started at all, and a stick that was re-plugged - it gets a new device
  number - makes the receiver start over within a few seconds. welle-cli itself
  would keep running on a "Null device" and never notice,
* waits longer between restarts each time (2 s ... 60 s),
* gives up after too many failures in a row and exits non-zero. The restart
  policy of the container then starts everything again.

Settings come from the environment and can be overridden by the control file
that the gateway writes (channel, gain, ppm, device). Everything read from
that file is validated; nothing from it ever reaches a shell.

Standard library only.
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import time
import urllib.request

CHANNEL_RE = re.compile(r"^(5|6|7|8|9|10|11|12|13)[A-F]$")
DEVICE_RE = re.compile(r"^[A-Za-z0-9_.:-]{0,32}$")

PORT = int(os.environ.get("DECODER_PORT", "7979"))
CONTROL_FILE = os.environ.get("DECODER_CONTROL_FILE", "/control/decoder.json")
STATE_FILE = os.environ.get("DECODER_STATE_FILE", "/run/decoder/state.json")
WELLE_CLI = os.environ.get("DECODER_WELLE_CLI", "/opt/welle/bin/welle-cli")
RTL_TCP = os.environ.get("DECODER_RTL_TCP", "rtl_tcp")
RTL_TCP_PORT = int(os.environ.get("DECODER_RTL_TCP_PORT", "1234"))
START_GRACE_S = float(os.environ.get("DECODER_START_GRACE_S", "45"))
UNRESPONSIVE_AFTER_S = float(os.environ.get("DECODER_UNRESPONSIVE_AFTER_S", "30"))
MAX_FAILURES = int(os.environ.get("DECODER_MAX_FAILURES", "8"))
STABLE_AFTER_S = 300.0
# USB vendor:product ids that count as "the stick" (RTL2832U based receivers).
# "any" switches the USB check off (remote rtl_tcp, other hardware).
USB_IDS = os.environ.get("DECODER_USB_IDS", "0bda:2838,0bda:2832").lower().replace(" ", "")
USB_SYSFS = os.environ.get("DECODER_USB_SYSFS", "/sys/bus/usb/devices")

_stop = False


def log(message: str) -> None:
    sys.stderr.write(f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} supervisor: {message}\n")
    sys.stderr.flush()


def load_settings() -> dict:
    """Environment defaults, overridden by valid entries of the control file."""
    settings = {
        "channel": os.environ.get("DECODER_CHANNEL", "5C").upper(),
        "gain": os.environ.get("DECODER_GAIN", "auto"),
        "ppm": os.environ.get("DECODER_PPM", "0"),
        "device": os.environ.get("DECODER_DEVICE", ""),
    }
    try:
        with open(CONTROL_FILE, encoding="utf-8") as fh:
            control = json.load(fh)
        if isinstance(control, dict):
            for key in settings:
                if key in control and control[key] is not None:
                    settings[key] = control[key]
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as exc:
        log(f"control file ignored: {exc}")
    return validate(settings)


def validate(raw: dict) -> dict:
    channel = str(raw.get("channel", "5C")).upper()
    if not CHANNEL_RE.match(channel):
        log(f"invalid channel {channel!r}, using 5C")
        channel = "5C"
    gain = raw.get("gain", "auto")
    if isinstance(gain, str) and gain.strip().lower() in ("auto", "", "-1"):
        gain_index = -1
    else:
        try:
            gain_index = int(float(gain))
        except (TypeError, ValueError):
            gain_index = -1
        if not 0 <= gain_index <= 60:
            log(f"invalid gain {gain!r}, using automatic gain")
            gain_index = -1
    try:
        ppm = int(float(raw.get("ppm", 0)))
    except (TypeError, ValueError):
        ppm = 0
    if not -200 <= ppm <= 200:
        log(f"ppm {ppm} out of range, using 0")
        ppm = 0
    device = str(raw.get("device", "") or "")
    if not DEVICE_RE.match(device):
        log("invalid device selector, using the first device")
        device = ""
    return {"channel": channel, "gain": gain_index, "ppm": ppm, "device": device}


def build_commands(settings: dict) -> tuple[list[str] | None, list[str]]:
    """(rtl_tcp command or None, welle-cli command). Lists only - never a shell string."""
    welle = [WELLE_CLI, "-c", settings["channel"], "-w", str(PORT), "-g", str(settings["gain"])]
    extra = os.environ.get("DECODER_EXTRA_ARGS", "").split()
    use_rtl_tcp = bool(settings["device"]) or settings["ppm"] != 0 or os.environ.get("DECODER_INPUT") == "rtl_tcp"
    if not use_rtl_tcp:
        return None, welle + ["-F", os.environ.get("DECODER_INPUT", "rtl_sdr")] + extra
    rtl_tcp = [RTL_TCP, "-a", "127.0.0.1", "-p", str(RTL_TCP_PORT)]
    if settings["device"]:
        rtl_tcp += ["-d", settings["device"]]  # index or serial number
    if settings["ppm"]:
        rtl_tcp += ["-P", str(settings["ppm"])]
    return rtl_tcp, welle + ["-F", f"rtl_tcp,127.0.0.1:{RTL_TCP_PORT}"] + extra


def usb_check_enabled() -> bool:
    return USB_IDS not in ("", "any") and os.environ.get("DECODER_INPUT", "rtl_sdr") in ("rtl_sdr", "rtl_tcp", "auto")


def usb_devices() -> list[tuple[str, str, str]] | None:
    """(bus number, device number, serial) of every matching stick, from sysfs.

    ``None`` when sysfs cannot be read - then nothing is concluded from it.
    """
    wanted = set(USB_IDS.split(","))
    found = []
    try:
        entries = os.listdir(USB_SYSFS)
    except OSError:
        return None

    def read(entry: str, name: str) -> str:
        try:
            with open(os.path.join(USB_SYSFS, entry, name), encoding="ascii", errors="replace") as fh:
                return fh.read().strip()
        except OSError:
            return ""

    for entry in entries:
        vendor = read(entry, "idVendor").lower()
        if not vendor:
            continue
        if f"{vendor}:{read(entry, 'idProduct').lower()}" in wanted:
            found.append((read(entry, "busnum"), read(entry, "devnum"), read(entry, "serial")))
    return sorted(found)


def status_document() -> dict | None:
    """Status of welle-cli's web interface, or None when it does not answer."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/mux.json", timeout=5) as response:
            if response.status != 200:
                return None
            document = json.loads(response.read(2_000_000))
            return document if isinstance(document, dict) and "demodulator" in document else None
    except Exception:  # noqa: BLE001 - any failure means "not responsive"
        return None


def write_state(**fields) -> None:
    try:
        os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
        tmp = STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"updated": time.time(), **fields}, fh)
        os.replace(tmp, STATE_FILE)
    except OSError:
        pass


def control_mtime() -> float:
    try:
        return os.stat(CONTROL_FILE).st_mtime
    except OSError:
        return 0.0


def terminate(process: subprocess.Popen | None) -> None:
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=8)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def run_once() -> str:
    """Run the receiver until it has to be restarted. Returns the reason."""
    settings = load_settings()
    seen_mtime = control_mtime()
    rtl_tcp_cmd, welle_cmd = build_commands(settings)
    rtl_tcp = None
    sticks = usb_devices() if usb_check_enabled() else None
    log(f"starting: channel={settings['channel']} gain={'auto' if settings['gain'] < 0 else settings['gain']} "
        f"ppm={settings['ppm']} device={settings['device'] or 'first'}")  # fmt: skip
    try:
        if rtl_tcp_cmd:
            rtl_tcp = subprocess.Popen(rtl_tcp_cmd, stdin=subprocess.DEVNULL)
            time.sleep(2.0)
            if rtl_tcp.poll() is not None:
                return f"rtl_tcp exited with code {rtl_tcp.returncode} (stick missing or in use?)"
        # stdout/stderr are inherited: the container log driver takes and rotates them, so a
        # full pipe can never block the receiver.
        welle = subprocess.Popen(welle_cmd, stdin=subprocess.DEVNULL)
    except OSError as exc:
        terminate(rtl_tcp)
        return f"cannot start: {exc}"

    started = time.monotonic()
    last_ok = None
    null_since = None
    try:
        while not _stop:
            time.sleep(2.0)
            if welle.poll() is not None:
                return f"welle-cli exited with code {welle.returncode}"
            if rtl_tcp is not None and rtl_tcp.poll() is not None:
                return f"rtl_tcp exited with code {rtl_tcp.returncode}"
            if control_mtime() != seen_mtime:
                if load_settings() != settings:
                    return "settings changed"
                seen_mtime = control_mtime()
            if sticks is not None:
                current = usb_devices()
                if current is not None and current != sticks:
                    # Removed, or re-plugged with a new device number: the open handle is dead.
                    return "usb device changed" if current else "usb device removed"
            now = time.monotonic()
            document = status_document()
            if document is not None:
                last_ok = now
                hardware = str(((document.get("receiver") or {}).get("hardware") or {}).get("name") or "")
                if "null device" in hardware.lower():
                    null_since = null_since or now
                    if now - null_since > 6:
                        return "welle-cli opened no SDR device (Null device)"
                else:
                    null_since = None
            write_state(running=True, settings=settings, responsive=last_ok is not None and now - last_ok < 10,
                        uptime_s=int(now - started))  # fmt: skip
            if last_ok is None and now - started > START_GRACE_S:
                return "web interface never came up"
            if last_ok is not None and now - last_ok > UNRESPONSIVE_AFTER_S:
                return "web interface stopped answering"
        return "stop requested"
    finally:
        terminate(welle)
        terminate(rtl_tcp)
        write_state(running=False, settings=settings, responsive=False, uptime_s=int(time.monotonic() - started))


def main() -> int:
    def on_signal(_signum, _frame) -> None:
        global _stop
        _stop = True

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    failures = 0
    waiting_since = None
    while not _stop:
        if usb_check_enabled() and usb_devices() == []:
            # No stick on the bus: starting the receiver would only produce a "Null device".
            if waiting_since is None or time.monotonic() - waiting_since >= 60:
                log(f"no RTL-SDR on the USB bus (ids {USB_IDS}); waiting for it")
                waiting_since = time.monotonic()
            write_state(running=False, no_device=True)
            time.sleep(3.0)
            continue
        waiting_since = None
        began = time.monotonic()
        reason = run_once()
        if _stop:
            break
        ran_for = time.monotonic() - began
        if reason in ("settings changed", "usb device changed", "usb device removed"):
            log(f"{reason}, restarting the receiver")
            failures = 0
            time.sleep(1.5)  # let the kernel finish enumerating a freshly plugged stick
            continue
        failures = 1 if ran_for > STABLE_AFTER_S else failures + 1
        if failures > MAX_FAILURES:
            log(f"giving up after {MAX_FAILURES} failed starts in a row ({reason}); leaving it to the container runtime")
            return 1
        delay = min(60.0, 2.0 ** failures)
        log(f"receiver stopped after {int(ran_for)} s: {reason}; restart {failures}/{MAX_FAILURES} in {int(delay)} s")
        slept = 0.0
        while slept < delay and not _stop:
            time.sleep(0.5)
            slept += 0.5
    log("stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
