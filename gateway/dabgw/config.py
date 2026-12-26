"""Configuration.

Three layers, later ones win:

1. built-in defaults (this file),
2. the TOML file named by ``DABGW_CONFIG`` (read only, lives on the config volume),
3. settings changed in the web interface, stored in the ``configuration`` table
   together with an audit record.

Secrets are never part of these layers. They come from files
(``DABGW_BOT_TOKEN_FILE`` ...) or, as a fallback, from environment variables
and are only ever reported as "set" / "not set".
"""

from __future__ import annotations

import copy
import ipaddress
import os
import re
import socket
import tomllib
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from .util import BAND_III_HZ, register_secret

DEFAULTS: dict[str, Any] = {
    "gateway": {
        "gateway_id": "mh-dab-01",
        "data_dir": "/data",
        "contracts_dir": "",  # empty: auto-detect
        "log_level": "INFO",
    },
    "decoder": {
        "backend": "welle",  # welle | none (replay/simulation only)
        "url": "http://decoder:7979",
        "control_file": "/control/decoder.json",
        "channel": "5C",
        "gain": "auto",  # "auto" or the index of a tuner gain step (welle-cli -g); dB is reported back
        "ppm": 0,
        "device": "",  # RTL-SDR serial or index; empty: first device
        "service_sid": "",  # hex SId of the ASA service to monitor continuously; empty: by label
        "service_label": "ASA DE",
        "mux_poll_s": 1.0,
        "journaline": "auto",  # auto | off - only backends exposing /journaline.json deliver it
        "http_timeout_s": 5.0,
        # One spectrum every so many seconds is kept (in memory, one hour) so that the
        # waterfall of the RF page has a past when the page is opened. 0: no history; the
        # decoder is then asked for its signal picture only while somebody looks at it.
        "signal_history_step_s": 5.0,
    },
    "receiver": {
        # Where the antenna stands: "latitude, longitude" in decimal degrees, e.g.
        # "50.5558, 9.6808". Empty: unknown. Used only inside the interface, to name the
        # transmitters of the single frequency network and to draw them on a map. It is
        # never part of an event, of the receiver status or of an export.
        "location": "",
        # Transmitters of the received ensemble (CSV, see config/transmitters.example.csv).
        # A missing file is not an error: identification codes are then shown without names.
        "transmitters_file": "/config/transmitters.csv",
    },
    "asa": {
        "confirmations": 2,  # identical observations needed before an alert is opened
        "incomplete_set_grace_s": 4.0,
        "pre_trigger_timeout_s": 20.0,
        "resume_window_s": 300.0,
        "heartbeat_close_confirmations": 2,
        "oe_lapse_s": 15.0,
        "text_settle_s": 6.0,
        "dls_baseline_guard_s": 6.0,
        "text_post_end_s": 30.0,
        "text_sources": ["dls", "journaline"],  # priority order
        "journaline_temporal_association": "unknown",  # unknown | complete (after live verification only)
        "content_hint_policy": "conflict_unknown",  # conflict_unknown | classify | annotate_only
        "ews_absent_s": 10.0,  # TS 104 089: no FIG 0/15 for 10 s -> not an EWS ensemble
        # Test location of the nationwide ASA function test on "DR Deutschland" (5C): a 30 s
        # test alert every five minutes for the published entry code 1253-3513-3668
        # (= Z1:894095, Eiffel Tower, Paris). Alerts for exactly that spot are marked as
        # function test; they are still archived and handed over. Empty list: no marking.
        "function_test_codes": ["Z1:894095"],
    },
    "bot": {
        "enabled": True,
        "url": "",  # base URL, e.g. https://hessenbot.lan:8443
        "ca_file": "",
        "allow_insecure_http": False,
        # Names for which plain HTTP is accepted because the traffic stays on this machine or
        # inside one Docker network (bot on the same device). The name must resolve to
        # loopback or private addresses only. compose.yml pins host.docker.internal to the host.
        "local_http_hosts": ["host.docker.internal"],
        "connect_timeout_s": 3.0,
        "timeout_s": 10.0,
        "max_request_bytes": 262144,
        "retry_max_s": 60.0,
        "auth_retry_s": 60.0,
        "parallel_alerts": 4,
        "status_interval_s": 60.0,
    },
    "aux": {
        "mode": "disabled",  # disabled | enabled_shadow | enabled
        "url": "http://processor:8080/api/v1/process",
        "timeout_s": 30.0,
        "max_attempts": 3,
        "max_utf8_bytes": 200,
        "reserved_utf8_bytes": 20,
        "max_parts": 4,  # radio messages a result may consist of
        "target_parts": 2,  # what a processor aims at if it can
        "language": "de-DE",
        "require_complete_text": True,
        "forward_statuses": ["candidate", "no_summary", "over_budget"],
    },
    "recording": {
        "fic_enabled": True,
        "fic_pre_s": 20.0,
        "fic_post_s": 10.0,
        "fic_max_s": 900.0,
        "audio_enabled": True,
        "audio_pre_s": 10.0,
        "audio_post_s": 5.0,
        "audio_max_s": 900.0,
        "artifact_quota_mb": 512,
        # Recordings of the function test repeat every five minutes; only the latest ones are kept.
        "function_test_keep": 3,
    },
    "retention": {
        "alerts_days": 365,
        "function_test_days": 7,  # instances of the ASA function test, delivered or not
        "decoder_events_days": 90,
        "rf_detail_days": 7,
        "rf_rollup_days": 90,
        "delivery_log_days": 90,
        "min_free_mb": 256,
    },
    "relevance": {
        "region_file": "",  # GeoJSON of the region of interest; empty: bundled outline of Hessen
        "region_name": "Hessen",
    },
    "ui": {
        "bind": "0.0.0.0",
        "port": 8080,
        "timezone": "Europe/Berlin",
        "session_hours": 12,
        "secure_cookie": False,
        "anonymous_read": False,  # true: read-only pages without login (trusted LAN only)
        # Background map. The gateway fetches the tiles itself and keeps them on disk, the
        # browser only ever talks to the gateway. Empty: no tiles, bundled outlines only.
        "map_tile_url": "https://tile.meshhessenclient.de/osm/{z}/{x}/{y}.png",
        "map_tile_url_dark": "https://tile.meshhessenclient.de/dark/{z}/{x}/{y}.png",
        "map_tile_token_header": "X-MH-Client",  # sent only when DABGW_TILE_TOKEN is set
        "map_attribution": "© OpenStreetMap-Mitwirkende · Kacheln: MeshHessen",
        "map_max_zoom": 18,
        "map_cache_mb": 200,
        "map_cache_days": 30,
    },
    "replay": {
        "fixtures_dir": "",  # empty: <contracts_dir>/fixtures/replay
        "target_url": "",  # empty: built-in simulated bot
        "speed": 0.0,  # 0 = as fast as possible, 1 = real time
    },
}

_HEX_SID = re.compile(r"^([0-9A-Fa-f]{4}|[0-9A-Fa-f]{8})?$")
_GATEWAY_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,62}$")


class ConfigError(ValueError):
    pass


def _number(lo: float, hi: float, integer: bool = False) -> Callable[[Any], Any]:
    def check(value: Any) -> Any:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ConfigError("Zahl erwartet")
        if not lo <= value <= hi:
            raise ConfigError(f"Wert muss zwischen {lo} und {hi} liegen")
        return int(value) if integer else float(value)

    return check


def _choice(*options: str) -> Callable[[Any], Any]:
    def check(value: Any) -> Any:
        if value not in options:
            raise ConfigError(f"erlaubt: {', '.join(options)}")
        return value

    return check


def _text(pattern: re.Pattern[str] | None = None, max_len: int = 200) -> Callable[[Any], Any]:
    def check(value: Any) -> Any:
        if not isinstance(value, str) or len(value) > max_len:
            raise ConfigError("Text erwartet")
        if pattern and not pattern.match(value):
            raise ConfigError("ungültiges Format")
        return value.strip()

    return check


def _boolean(value: Any) -> bool:
    if not isinstance(value, bool):
        raise ConfigError("true/false erwartet")
    return value


def _gain(value: Any) -> Any:
    """welle-cli takes the index of a gain step of the tuner, not a value in dB."""
    if value == "auto":
        return value
    if isinstance(value, float) and not value.is_integer():
        raise ConfigError("Gain ist 'auto' oder ein ganzzahliger Stufenindex des Tuners")
    return _number(0, 60, integer=True)(value)


def _channel(value: Any) -> str:
    if not isinstance(value, str) or value.upper() not in BAND_III_HZ:
        raise ConfigError("unbekannter Band-III-Kanal")
    return value.upper()


def _http_url(allow_empty: bool) -> Callable[[Any], Any]:
    def check(value: Any) -> Any:
        if not isinstance(value, str) or len(value) > 300:
            raise ConfigError("URL erwartet")
        value = value.strip()
        if not value:
            if allow_empty:
                return value
            raise ConfigError("URL fehlt")
        parts = urlsplit(value)
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password:
            raise ConfigError("nur http(s)://host[:port][/pfad] ohne Zugangsdaten")
        return value.rstrip("/") if parts.path in ("", "/") else value

    return check


def _location(value: Any) -> str:
    """"latitude, longitude" in decimal degrees (comma or semicolon); empty: unknown."""
    if not isinstance(value, str) or len(value) > 60:
        raise ConfigError("Text erwartet")
    value = value.strip()
    if not value:
        return ""
    if parse_location(value) is None:
        raise ConfigError("Breite, Länge in Dezimalgrad erwartet, z. B. 50.5558, 9.6808")
    lat, lon = parse_location(value)  # type: ignore[misc]
    return f"{lat:.5f}, {lon:.5f}"


def parse_location(value: str) -> tuple[float, float] | None:
    match = re.match(r"^\s*(-?\d{1,2}(?:[.,]\d+)?)\s*[;, ]\s*(-?\d{1,3}(?:[.,]\d+)?)\s*$", value or "")
    if not match:
        return None
    lat, lon = (float(part.replace(",", ".")) for part in match.groups())
    return (lat, lon) if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0 else None


def _tile_url(value: Any) -> str:
    """Tile address with the placeholders {z}, {x} and {y}; empty switches tiles off."""
    if not isinstance(value, str) or len(value) > 300:
        raise ConfigError("Text erwartet")
    value = value.strip()
    if not value:
        return ""
    if not re.match(r"^https?://[A-Za-z0-9.-]+(:\d{1,5})?/[A-Za-z0-9._~/{}@=&?%+-]*$", value):
        raise ConfigError("Adresse in der Form https://server/pfad/{z}/{x}/{y}.png erwartet")
    if any(part not in value for part in ("{z}", "{x}", "{y}")):
        raise ConfigError("die Platzhalter {z}, {x} und {y} müssen vorkommen")
    if re.search(r"\{(?!z\}|x\}|y\})", value) or value.count("{") != value.count("}"):
        raise ConfigError("nur die Platzhalter {z}, {x} und {y} sind erlaubt")
    return value


# Settings that may be changed at runtime through the web interface (admin only).
EDITABLE: dict[str, Callable[[Any], Any]] = {
    "gateway.gateway_id": _text(_GATEWAY_ID, 63),
    "decoder.channel": _channel,
    "decoder.gain": _gain,
    "decoder.ppm": _number(-200, 200, integer=True),
    "decoder.device": _text(re.compile(r"^[A-Za-z0-9_.:-]{0,32}$"), 32),
    "decoder.service_sid": _text(_HEX_SID, 8),
    "decoder.service_label": _text(None, 16),
    "bot.enabled": _boolean,
    "bot.url": _http_url(allow_empty=True),
    "bot.ca_file": _text(re.compile(r"^(/[A-Za-z0-9._/-]{1,200})?$"), 201),
    "bot.status_interval_s": _number(10, 3600),
    "aux.mode": _choice("disabled", "enabled_shadow", "enabled"),
    "aux.url": _http_url(allow_empty=False),
    "aux.timeout_s": _number(1, 120),
    "aux.max_utf8_bytes": _number(160, 200, integer=True),
    "aux.reserved_utf8_bytes": _number(0, 100, integer=True),
    "aux.max_parts": _number(1, 10, integer=True),
    "aux.target_parts": _number(1, 10, integer=True),
    "recording.audio_enabled": _boolean,
    "recording.fic_enabled": _boolean,
    "recording.artifact_quota_mb": _number(16, 100_000, integer=True),
    "retention.alerts_days": _number(1, 3650, integer=True),
    "retention.function_test_days": _number(1, 3650, integer=True),
    "retention.decoder_events_days": _number(1, 3650, integer=True),
    "retention.rf_detail_days": _number(1, 365, integer=True),
    "retention.rf_rollup_days": _number(1, 3650, integer=True),
    "retention.delivery_log_days": _number(1, 3650, integer=True),
    "retention.min_free_mb": _number(32, 1_000_000, integer=True),
    "receiver.location": _location,
    "ui.timezone": _text(re.compile(r"^[A-Za-z0-9_+/-]{1,64}$"), 64),
    "ui.map_tile_url": _tile_url,
    "ui.map_tile_url_dark": _tile_url,
}

# Values that say something about the operator rather than about the device: they are
# masked in the audit log and left out of exports.
PRIVATE = {"receiver.location"}

# Changing these needs a decoder restart / retune and briefly interrupts reception.
RECEPTION_AFFECTING = {"decoder.channel", "decoder.gain", "decoder.ppm", "decoder.device"}


def _deep_merge(base: dict, extra: dict) -> None:
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _deep_merge(base[key], value)
        else:
            base[key] = value


def _read_secret(name: str) -> str | None:
    """``<NAME>_FILE`` wins over ``<NAME>``; trailing newlines are dropped."""
    path = os.environ.get(f"{name}_FILE")
    if path:
        try:
            value = Path(path).read_text(encoding="utf-8").strip()
        except OSError:
            value = ""
        if value:
            register_secret(value)
            return value
    value = os.environ.get(name, "").strip()
    if value:
        register_secret(value)
        return value
    return None


class Settings:
    def __init__(self, file_values: dict | None = None, overrides: dict[str, Any] | None = None) -> None:
        self._file = file_values or {}
        self._overrides: dict[str, Any] = {}
        self._tree: dict[str, Any] = {}
        self._rebuild()
        for key, value in (overrides or {}).items():
            self.set_override(key, value, validate=True, ignore_invalid=True)

    # -- construction -------------------------------------------------------

    @classmethod
    def load(cls, path: str | os.PathLike[str] | None = None) -> "Settings":
        path = path or os.environ.get("DABGW_CONFIG") or ""
        values: dict = {}
        if path and Path(path).is_file():
            with open(path, "rb") as fh:
                values = tomllib.load(fh)
        settings = cls(values)
        for env, key in (
            ("DABGW_DATA_DIR", "gateway.data_dir"),
            ("DABGW_CONTRACTS_DIR", "gateway.contracts_dir"),
            ("DABGW_GATEWAY_ID", "gateway.gateway_id"),
            ("DABGW_DECODER_URL", "decoder.url"),
            ("DABGW_DECODER_BACKEND", "decoder.backend"),
            ("DABGW_BOT_URL", "bot.url"),
            ("DABGW_REPLAY_TARGET_URL", "replay.target_url"),
            ("DABGW_UI_PORT", "ui.port"),
        ):
            if os.environ.get(env):
                value: Any = os.environ[env]
                if key == "ui.port":
                    value = int(value)
                settings._set_file_value(key, value)
        return settings

    def _set_file_value(self, key: str, value: Any) -> None:
        section, name = key.split(".", 1)
        self._file.setdefault(section, {})[name] = value
        self._rebuild()

    def _rebuild(self) -> None:
        tree = copy.deepcopy(DEFAULTS)
        _deep_merge(tree, copy.deepcopy(self._file))
        for key, value in self._overrides.items():
            section, name = key.split(".", 1)
            tree.setdefault(section, {})[name] = value
        self._tree = tree

    # -- access -------------------------------------------------------------

    def get(self, key: str) -> Any:
        section, name = key.split(".", 1)
        return self._tree[section][name]

    def section(self, name: str) -> dict[str, Any]:
        return self._tree[name]

    def set_override(self, key: str, value: Any, validate: bool = True, ignore_invalid: bool = False) -> Any:
        if key not in EDITABLE:
            if ignore_invalid:
                return None
            raise ConfigError(f"Einstellung {key} ist nicht änderbar")
        if validate:
            try:
                value = EDITABLE[key](value)
            except ConfigError:
                if ignore_invalid:
                    return None
                raise
        self._overrides[key] = value
        self._rebuild()
        return value

    def editable_snapshot(self) -> dict[str, Any]:
        return {key: self.get(key) for key in EDITABLE}

    # -- derived ------------------------------------------------------------

    @property
    def data_dir(self) -> Path:
        return Path(self.get("gateway.data_dir"))

    @property
    def frequency_hz(self) -> int | None:
        return BAND_III_HZ.get(str(self.get("decoder.channel")).upper())

    @property
    def contracts_dir(self) -> Path:
        configured = self.get("gateway.contracts_dir")
        if configured:
            return Path(configured)
        here = Path(__file__).resolve()
        for parent in here.parents:
            candidate = parent / "contracts"
            if (candidate / "schema").is_dir():
                return candidate
        raise ConfigError("contracts directory not found; set gateway.contracts_dir")

    # -- secrets ------------------------------------------------------------

    @staticmethod
    def bot_token() -> str | None:
        return _read_secret("DABGW_BOT_TOKEN")

    @staticmethod
    def admin_password() -> str | None:
        return _read_secret("DABGW_ADMIN_PASSWORD")

    @staticmethod
    def viewer_password() -> str | None:
        return _read_secret("DABGW_VIEWER_PASSWORD")

    @staticmethod
    def tile_token() -> str | None:
        return _read_secret("DABGW_TILE_TOKEN")


def is_loopback_host(host: str) -> bool:
    if host in ("localhost",):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def resolves_locally(host: str) -> bool | None:
    """Does ``host`` resolve to loopback, private or link-local addresses only?

    ``None`` when the name cannot be resolved at all.
    """
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return None
    addresses = {str(info[4][0]).split("%", 1)[0] for info in infos}
    if not addresses:
        return None
    for text in addresses:
        try:
            address = ipaddress.ip_address(text)
        except ValueError:
            return False
        if not (address.is_loopback or address.is_private or address.is_link_local):
            return False
    return True


def bot_url_security(url: str, allow_insecure_http: bool, local_http_hosts: list[str] | tuple[str, ...] = (),
                     resolver: Callable[[str], bool | None] = resolves_locally) -> tuple[str | None, str | None]:  # fmt: skip
    """Classify the bot URL.

    Returns ``(kind, problem)``: kind is ``tls``, ``http_loopback``, ``http_local_host`` or
    ``http_allowed`` when the URL may be used, otherwise ``None`` with a human readable reason.

    Plain HTTP carries the bearer token in clear text. It is accepted only where the
    traffic cannot leave the machine (loopback, or a name listed in ``local_http_hosts``
    that resolves to local addresses), or where the operator explicitly took the
    responsibility for a secured tunnel or isolated network.
    """
    if not url:
        return None, "kein Hessenbot-Ziel konfiguriert"
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme == "https":
        return "tls", None
    if parts.scheme != "http":
        return None, "nur http(s) wird unterstützt"
    if is_loopback_host(host):
        return "http_loopback", None
    if host in {h.lower() for h in local_http_hosts}:
        local = resolver(host)
        if local is True:
            return "http_local_host", None
        if local is None:
            return None, (
                f"{host} ist nicht auflösbar (im Compose-Setup fehlt extra_hosts bzw. das gemeinsame Docker-Netz)"
            )
        return None, f"{host} zeigt auf eine öffentliche Adresse; unverschlüsseltes HTTP wird dorthin nicht gesendet"
    if allow_insecure_http:
        return "http_allowed", None
    return None, (
        "unverschlüsseltes HTTP ist nur zu Zielen auf demselben Gerät erlaubt (127.0.0.1 bzw. bot.local_http_hosts); "
        "für ein anderes Gerät https mit bot.ca_file verwenden oder bot.allow_insecure_http bewusst setzen"
    )


def check_bot_url(url: str, allow_insecure_http: bool, local_http_hosts: list[str] | tuple[str, ...] = ()) -> str | None:
    """Return a human readable reason when the bot URL must not be used."""
    return bot_url_security(url, allow_insecure_http, local_http_hosts)[1]
