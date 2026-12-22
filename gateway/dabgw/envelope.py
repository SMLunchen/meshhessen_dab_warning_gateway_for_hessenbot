"""Building API v1 envelopes from the state of a warning instance.

The envelope is built once, validated against the shared schema, serialised
canonically and stored. The stored string is what the outbox sends, so the
archive and the wire can never drift apart.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .contracts import SCHEMA_VERSION
from .fic.ews import STAGE_TEST
from .fic.location import LocationCodeError, to_geometry
from .text import TextSnapshot
from .util import canonical_json, hex_id, rfc3339, sha256_hex, sid_hex

EVENT_OBSERVED = "warning.observed"
EVENT_UPDATED = "warning.updated"
EVENT_TRANSMISSION_ENDED = "warning.transmission_ended"
EVENT_ENRICHED = "warning.enriched"
EVENT_ALL_CLEAR = "warning.all_clear"

AREA_ENSEMBLE = "ensemble"
AREA_CODED = "coded"
AREA_UNKNOWN = "unknown"

_STAGE_KIND = {0: "alert", 1: "update", 2: "alert", 3: "alert", 4: "alert", 5: "update", 6: "alert", 7: "alert"}


def kind_for_stage(stage: int | None) -> str:
    """Stage (TS 104 089, annex E) to warning.kind.

    Start, Repeat and Critical stages announce an alert, Update stages carry new
    information about an ongoing incident. Without a received Stage field the
    kind is unknown. ``all_clear`` is never derived from signalling.
    """
    return "unknown" if stage is None else _STAGE_KIND[stage]


def signalled_test_status(stage: int | None) -> str:
    if stage is None:
        return "unknown"
    return "test" if stage == STAGE_TEST else "actual"


@dataclass
class SourceContext:
    """Receiver side facts that go into ``source``."""

    gateway_id: str
    mode: str
    channel: str | None
    frequency_hz: int | None
    decoder_name: str
    decoder_version: str
    decoder_commit: str | None = None


@dataclass
class AlertFacts:
    """Everything known about one warning instance at the moment of an event."""

    alert_id: str
    revision: int
    phase: str
    ensemble_id: int | None
    ensemble_label: str | None
    ecc: int | None
    service_id: int | None
    service_label: str | None
    subchannel_id: int | None
    incident_id: int | None
    stage_raw: int | None
    other_ensemble_id: int | None
    test_status: str
    area_scope: str
    area_complete: bool
    location_codes: tuple[str, ...]
    text: TextSnapshot
    raw_sha256: str | None
    notes: list[str] = field(default_factory=list)


def build_area(scope: str, complete: bool, codes: tuple[str, ...], notes: list[str]) -> dict[str, Any]:
    if scope == AREA_ENSEMBLE:
        # Signalled without location codes: the coverage area of the ensemble carrying
        # the alert. Its outline is not transmitted, so there is no geometry.
        return {"description": None, "location_codes": [], "geometry": None, "scope": AREA_ENSEMBLE, "status": "known"}
    if scope == AREA_CODED:
        geometry = None
        status = "known" if complete else "partial"
        try:
            geometry = to_geometry(list(codes))
        except LocationCodeError as exc:
            status = "partial"
            notes.append(f"area_geometry_unavailable:{exc}")
        return {
            "description": None,
            "location_codes": list(codes),
            "geometry": geometry,
            "scope": AREA_CODED,
            "status": status,
        }
    return {"description": None, "location_codes": [], "geometry": None, "scope": AREA_UNKNOWN, "status": "unknown"}


def build_envelope(
    ctx: SourceContext,
    facts: AlertFacts,
    event_type: str,
    event_id: str,
    observed_at: datetime,
    time_quality: str,
    reception: dict | None,
) -> dict[str, Any]:
    notes = list(dict.fromkeys(facts.notes + list(facts.text.notes)))
    area = build_area(facts.area_scope, facts.area_complete, facts.location_codes, notes)
    text = facts.text
    evidence = {
        "raw_ref": f"gw:{ctx.gateway_id}:alert:{facts.alert_id}",
        "raw_sha256": facts.raw_sha256,
        "original_text_sha256": sha256_hex(text.text) if text.text else None,
        "notes": notes[:50],
    }
    return {
        "schema_version": SCHEMA_VERSION,
        "event_id": event_id,
        "gateway_id": ctx.gateway_id,
        "event_type": event_type,
        "mode": ctx.mode,
        "observed_at": rfc3339(observed_at),
        "time_quality": time_quality,
        "alert_id": facts.alert_id,
        "revision": facts.revision,
        "source": {
            "transport": "dab_asa",
            "broadcaster": None,
            "channel": ctx.channel,
            "frequency_hz": ctx.frequency_hz,
            "ensemble_id": hex_id(facts.ensemble_id, 4),
            "ensemble_label": facts.ensemble_label,
            "ecc": hex_id(facts.ecc, 2),
            "service_id": sid_hex(facts.service_id),
            "service_label": facts.service_label,
            "subchannel_id": facts.subchannel_id,
            "incident_id": facts.incident_id,
            "phase": facts.phase,
            "stage_raw": facts.stage_raw,
            "other_ensemble_id": hex_id(facts.other_ensemble_id, 4),
            "cap_identifier": None,
            "decoder_name": ctx.decoder_name,
            "decoder_version": ctx.decoder_version,
            "decoder_commit": ctx.decoder_commit,
        },
        "warning": {
            "kind": kind_for_stage(facts.stage_raw),
            "test_status": facts.test_status,
            "authority": None,
            "headline": text.headline,
            "event": None,
            "description": None,
            "instruction": None,
            "severity": None,
            "urgency": None,
            "certainty": None,
            "original_text": text.text,
            "text_origin": text.origin,
            "content_status": text.status,
            "language": text.language,
            "issued_at": None,
            "onset_at": None,
            "expires_at": None,
            "area": area,
        },
        "reception": reception,
        "processor": None,
        "evidence": evidence,
    }


def build_enriched(original: dict[str, Any], processor: dict[str, Any], event_id: str, observed_at: datetime,
                   time_quality: str) -> dict[str, Any]:  # fmt: skip
    """``warning.enriched``: source and warning are taken over unchanged from the
    original revision, only the processor result is added."""
    envelope = {
        key: original[key]
        for key in ("schema_version", "gateway_id", "mode", "alert_id", "revision", "source", "warning")
    }
    evidence = dict(original.get("evidence") or {})
    evidence["original_text_sha256"] = sha256_hex(original["warning"]["original_text"])
    envelope.update(
        event_id=event_id,
        event_type=EVENT_ENRICHED,
        observed_at=rfc3339(observed_at),
        time_quality=time_quality,
        reception=None,
        processor=processor,
        evidence=evidence,
    )
    return envelope


def serialise(envelope: dict[str, Any]) -> tuple[str, str]:
    payload = canonical_json(envelope)
    return payload, sha256_hex(payload)
