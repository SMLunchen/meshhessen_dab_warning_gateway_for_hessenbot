"""Small shared helpers: time formatting, canonical JSON, hashing, redaction."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import datetime, timezone
from typing import Any

# DAB band III centre frequencies in Hz (ETSI EN 300 401 / TR 101 496).
BAND_III_HZ = {
    "5A": 174_928_000, "5B": 176_640_000, "5C": 178_352_000, "5D": 180_064_000,
    "6A": 181_936_000, "6B": 183_648_000, "6C": 185_360_000, "6D": 187_072_000,
    "7A": 188_928_000, "7B": 190_640_000, "7C": 192_352_000, "7D": 194_064_000,
    "8A": 195_936_000, "8B": 197_648_000, "8C": 199_360_000, "8D": 201_072_000,
    "9A": 202_928_000, "9B": 204_640_000, "9C": 206_352_000, "9D": 208_064_000,
    "10A": 209_936_000, "10B": 211_648_000, "10C": 213_360_000, "10D": 215_072_000,
    "11A": 216_928_000, "11B": 218_640_000, "11C": 220_352_000, "11D": 222_064_000,
    "12A": 223_936_000, "12B": 225_648_000, "12C": 227_360_000, "12D": 229_072_000,
    "13A": 230_784_000, "13B": 232_496_000, "13C": 234_208_000, "13D": 235_776_000,
    "13E": 237_488_000, "13F": 239_200_000,
}  # fmt: skip


def rfc3339(dt: datetime) -> str:
    """UTC timestamp with second resolution, as used on the wire."""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def rfc3339_ms(dt: datetime) -> str:
    """UTC timestamp with millisecond resolution, for local records."""
    dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def parse_rfc3339(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(timezone.utc)


def canonical_json(obj: Any) -> str:
    """Stable, compact UTF-8 JSON. The string is what gets hashed, stored and sent."""
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_hex(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def utf8_len(text: str) -> int:
    return len(text.encode("utf-8"))


def hex_id(value: int | None, width: int) -> str | None:
    return None if value is None else f"{value:0{width}X}"


def sid_hex(sid: int | None) -> str | None:
    if sid is None:
        return None
    return f"{sid:04X}" if sid <= 0xFFFF else f"{sid:08X}"


# --------------------------------------------------------------------------- redaction

_SECRET_VALUES: set[str] = set()
_BEARER_RE = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]{6,}")
_KEYVAL_RE = re.compile(r"(?i)\b(token|password|passwort|secret|authorization)(\"?\s*[:=]\s*\"?)([^\s\",;]+)")


def register_secret(value: str | None) -> None:
    """Make sure a known secret never reaches logs, UI or exports verbatim."""
    if value and len(value) >= 4:
        _SECRET_VALUES.add(value)


def redact(text: str) -> str:
    for secret in _SECRET_VALUES:
        if secret in text:
            text = text.replace(secret, "***")
    text = _BEARER_RE.sub(r"\1***", text)
    return _KEYVAL_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}***", text)


class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # pragma: no cover - never break logging
            return True
        redacted = redact(message)
        if redacted != message:
            record.msg, record.args = redacted, ()
        return True


def setup_logging(level: str = "INFO") -> None:
    """Log to stderr only; rotation is the job of the container log driver."""
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    handler.addFilter(RedactingFilter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level.upper())
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
