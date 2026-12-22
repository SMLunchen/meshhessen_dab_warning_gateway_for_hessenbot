"""Collecting the warning text that belongs to an alert.

Two sources are supported, both only with what was actually received:

``dls``         Dynamic label of the audio service that carries the alert
                message. This is the link defined by ETSI TS 104 089: the Id
                field of FIG 0/15 names the sub-channel, the service with an
                audio component in that sub-channel provides the dynamic label.
``journaline``  Objects of a Journaline data service. There is no normative
                link between a Journaline object and an alert, the association
                is by time only and is reported as such.

General programme information must not become warning text. For the dynamic
label this is ensured by a *baseline*: when the service was already being
decoded before the alert, the label that was on air before the trigger is
known and ignored. Without a baseline the completeness is reported as
``unknown`` instead of ``complete``.

"complete" needs evidence: either a whole cycle of the label carousel was
observed (the first label came round again), or the End phase was received and
the labels between Trigger and End are therefore all there. It says nothing
about the MoWaS original.

Note on welle-cli: its label decoder reports a label once per toggle of the
DLS toggle bit. Plain repetitions of an unchanged label are not visible, so a
single unchanged label only becomes "complete" with the End phase.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

ORIGIN_NONE = "none"
ORIGIN_DLS = "dls"
ORIGIN_JOURNALINE = "journaline"
ORIGIN_OTHER = "other"

STATUS_ABSENT = "absent"
STATUS_PARTIAL = "partial"
STATUS_COMPLETE = "complete"
STATUS_UNKNOWN = "unknown"

# DAB language codes (ETSI TS 101 756, table 9) -> BCP 47 primary language.
DAB_LANGUAGES = {
    0x01: "sq", 0x02: "br", 0x03: "ca", 0x04: "hr", 0x05: "cy", 0x06: "cs", 0x07: "da",
    0x08: "de", 0x09: "en", 0x0A: "es", 0x0B: "eo", 0x0C: "et", 0x0D: "eu", 0x0E: "fo",
    0x0F: "fr", 0x10: "fy", 0x11: "ga", 0x12: "gd", 0x13: "gl", 0x14: "is", 0x15: "it",
    0x17: "la", 0x18: "lv", 0x19: "lb", 0x1A: "lt", 0x1B: "hu", 0x1C: "mt", 0x1D: "nl",
    0x1E: "no", 0x1F: "oc", 0x20: "pl", 0x21: "pt", 0x22: "ro", 0x23: "rm", 0x24: "sr",
    0x25: "sk", 0x26: "sl", 0x27: "fi", 0x28: "sv", 0x29: "tr",
}  # fmt: skip


@dataclass(frozen=True)
class TextSnapshot:
    text: str | None = None
    origin: str = ORIGIN_NONE
    status: str = STATUS_ABSENT
    language: str | None = None
    headline: str | None = None
    structure: dict = field(default_factory=dict)
    notes: tuple[str, ...] = ()

    def same_content(self, other: "TextSnapshot") -> bool:
        return (self.text, self.origin, self.status, self.headline, self.language) == (
            other.text, other.origin, other.status, other.headline, other.language,
        )  # fmt: skip


EMPTY = TextSnapshot()


def _clean(label: str) -> str:
    """Remove transport padding only; the wording is never touched."""
    return label.replace("\x00", "").strip()


class DlsCollector:
    def __init__(
        self,
        service_id: int | None,
        baseline_known: bool,
        baseline: str | None,
        language: str | None,
        baseline_uncertain: bool = False,
    ) -> None:
        self.service_id = service_id
        self.baseline_known = baseline_known
        self.baseline_uncertain = baseline_uncertain
        self.baseline = _clean(baseline) if baseline else None
        self.language = language
        self.sequence: list[str] = []
        self.receptions: list[dict] = []
        self.cycle_complete = False
        self.complete_basis: str | None = None
        self.ignored_baseline = 0
        self._last: str | None = None
        self.closed = False

    def add(self, label: str, at_iso: str) -> bool:
        """One reception of a complete dynamic label. Returns True when the text changed."""
        if self.closed:
            return False
        label = _clean(label)
        if not label:
            return False
        if self.baseline is not None and label == self.baseline:
            self.ignored_baseline += 1
            return False
        if len(self.receptions) < 200:
            self.receptions.append({"at": at_iso, "label": label})
        changed = False
        if label not in self.sequence:
            self.sequence.append(label)
            self.cycle_complete = False
            changed = True
        elif label == self.sequence[0] and self._last == self.sequence[-1] and not self.cycle_complete:
            # The first label follows the last one: one whole carousel cycle was seen.
            self.cycle_complete = True
            self.complete_basis = "carousel_cycle_observed"
            changed = True
        self._last = label
        return changed

    def close(self, end_observed: bool = False) -> None:
        """The alert message ended; later labels belong to the programme again.

        With an observed End phase every label sent between Trigger and End was
        received, which completes the text. Without it (reception gap) nothing
        can be said about what was missed.
        """
        if self.closed:
            return
        self.closed = True
        if end_observed and self.sequence and not self.cycle_complete:
            self.cycle_complete = True
            self.complete_basis = "all_labels_until_end_phase"

    def snapshot(self) -> TextSnapshot:
        if not self.sequence:
            return EMPTY
        notes: list[str] = []
        if not self.baseline_known:
            status = STATUS_UNKNOWN
            notes.append("dls_baseline_unknown: label before the alert was not observed")
        elif self.baseline_uncertain:
            status = STATUS_UNKNOWN
            notes.append("dls_baseline_uncertain: label changed shortly before the trigger")
        elif self.cycle_complete:
            status = STATUS_COMPLETE
        else:
            status = STATUS_PARTIAL
        return TextSnapshot(
            text="\n".join(self.sequence),
            origin=ORIGIN_DLS,
            status=status,
            language=self.language,
            structure={
                "source": "dls",
                "service_id": None if self.service_id is None else f"{self.service_id:04X}",
                "labels": list(self.sequence),
                "receptions": list(self.receptions),
                "complete_basis": self.complete_basis,
                "baseline_known": self.baseline_known,
                "baseline_uncertain": self.baseline_uncertain,
                "baseline_label": self.baseline,
                "baseline_receptions_ignored": self.ignored_baseline,
            },
            notes=tuple(notes),
        )


class JournalineCollector:
    """New or changed Journaline objects during the alert window."""

    def __init__(self, baseline: dict[int, str] | None, association_status: str) -> None:
        self.baseline = baseline  # object id -> content hash; None: not known
        self.association_status = association_status if association_status in (STATUS_COMPLETE,) else STATUS_UNKNOWN
        self.objects: dict[int, dict] = {}
        self.closed = False

    def add(self, object_id: int, obj_type: int | None, title: str, body: str, content_hash: str, at_iso: str) -> bool:
        if self.closed:
            return False
        title, body = _clean(title or ""), (body or "").replace("\x00", "").strip()
        if not title and not body:
            return False
        if self.baseline is not None and self.baseline.get(object_id) == content_hash:
            return False
        known = self.objects.get(object_id)
        if known and known["hash"] == content_hash:
            return False
        self.objects[object_id] = {
            "object_id": object_id, "type": obj_type, "title": title, "body": body,
            "hash": content_hash, "at": at_iso,
        }  # fmt: skip
        return True

    def close(self) -> None:
        self.closed = True

    def snapshot(self) -> TextSnapshot:
        if not self.objects:
            return EMPTY
        ordered = [self.objects[k] for k in sorted(self.objects)]
        parts = [o["title"] + ("\n" + o["body"] if o["body"] and o["title"] else o["body"]) for o in ordered]
        notes = ["journaline_association: by time only, no normative link to the alert"]
        if self.baseline is None:
            notes.append("journaline_baseline_unknown: objects before the alert were not observed")
        status = self.association_status if self.baseline is not None else STATUS_UNKNOWN
        return TextSnapshot(
            text="\n\n".join(parts),
            origin=ORIGIN_JOURNALINE,
            status=status,
            language=None,
            headline=ordered[0]["title"] or None if len(ordered) == 1 else None,
            structure={"source": "journaline", "objects": ordered, "baseline_known": self.baseline is not None},
            notes=tuple(notes),
        )


def choose(snapshots: dict[str, TextSnapshot], priority: list[str]) -> TextSnapshot:
    """First source in priority order that has text; the others stay in the archive."""
    chosen = EMPTY
    for origin in priority:
        snap = snapshots.get(origin)
        if snap and snap.text:
            chosen = snap
            break
    else:
        for snap in snapshots.values():
            if snap.text:
                chosen = snap
                break
    if not chosen.text:
        return EMPTY
    others = {o: s.structure for o, s in snapshots.items() if s.text and s is not chosen}
    if others:
        structure = dict(chosen.structure)
        structure["other_sources"] = others
        chosen = TextSnapshot(
            chosen.text, chosen.origin, chosen.status, chosen.language, chosen.headline, structure,
            chosen.notes + tuple(f"additional_text_source_archived:{o}" for o in others),
        )  # fmt: skip
    return chosen


# --------------------------------------------------------------------------- content hints

HINT_RULESET_VERSION = "1"

_TEST_MARKERS = re.compile(
    r"\b(probewarnung|probealarm|testwarnung|testalarm|warntag|übung|uebung|test[- ]?meldung|testmeldung)\b",
    re.IGNORECASE,
)
_NEGATION_BEFORE = re.compile(r"\b(kein|keine|keinen|nicht|no|not)\s+(?:\w+\s+){0,2}$", re.IGNORECASE)
_ALL_CLEAR_MARKERS = re.compile(r"\b(entwarnung|aufgehoben|aufhebung|gefahr\s+(ist\s+)?vorüber)\b", re.IGNORECASE)


def content_hints(text: str | None) -> tuple[str | None, list[str]]:
    """Look for explicit test and all-clear wording in the received text.

    Returns ``(test_marker, notes)``. ``test_marker`` is the matched word when the
    text itself calls the message a test and the word is not negated
    ("keine Übung"). The hints never change the text and never decide anything on
    their own; see ``asa.content_hint_policy``.
    """
    if not text:
        return None, []
    notes: list[str] = []
    marker: str | None = None
    for m in _TEST_MARKERS.finditer(text):
        if _NEGATION_BEFORE.search(text[: m.start()]):
            notes.append(f"content_hint:negated_test_marker:{m.group(0)}")
            continue
        marker = marker or m.group(0)
    if marker:
        notes.append(f"content_hint:test_marker:{marker}:ruleset={HINT_RULESET_VERSION}")
    m = _ALL_CLEAR_MARKERS.search(text)
    if m:
        notes.append(
            f"content_hint:all_clear_wording:{m.group(0)}:not evaluated automatically, needs operator review"
        )
    return marker, notes
