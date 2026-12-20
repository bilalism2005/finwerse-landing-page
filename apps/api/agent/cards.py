"""Explainer cards: file format, loader, validation and matcher (spec/capabilities/explainer-cards.md).

One JSON file per card under agent/cards/. Loaded once at start; a file that fails to parse or to
validate is skipped, logged at ERROR with its path, and the API still starts (External Calls table).
Only cards whose status is in `matchable` are ever attached (rule 2: default {"reviewed"}); a
"draft" card is never shown unless a test or an explicit setting widens `matchable`.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from .schema import Fact
from .text_rules import find_banned_any_form

logger = logging.getLogger(__name__)

DEFAULT_CARD_DIR = os.path.join(os.path.dirname(__file__), "cards")

REQUIRED_FIELDS = (
    "card_id", "name", "kind", "what_it_is", "how_to_read", "usually_implies", "would_change_it",
    "common_mistake", "base_rate_ref", "applies_to", "aliases", "learn_more", "version", "status",
    "reviewed_by", "reviewed_at", "text_origin", "language",
)
KINDS = ("signal", "score", "label", "term", "status")
STATUSES = ("draft", "reviewed", "dormant", "retired")
TEXT_FIELDS = ("name", "what_it_is", "usually_implies", "would_change_it", "common_mistake")
_SENTENCE_END_RE = re.compile(r"[.!?](?:\s|$)")


@dataclass
class Card:
    raw: Dict[str, Any]
    path: str = ""

    @property
    def card_id(self) -> str:
        return self.raw["card_id"]

    @property
    def status(self) -> str:
        return self.raw["status"]

    @property
    def name(self) -> str:
        return self.raw["name"]

    @property
    def bands(self) -> List[Dict[str, Any]]:
        return self.raw["how_to_read"].get("bands", [])

    def all_text(self) -> str:
        parts = [self.raw.get(f, "") or "" for f in TEXT_FIELDS] + [self.raw.get("short_meaning", "") or ""]
        for b in self.bands:
            parts.append(b.get("reading", ""))
            parts.append(b.get("plain_reading", "") or "")
            parts.append(b.get("range_text", ""))
        parts.extend(self.raw.get("aliases", []))
        return "\n".join(parts)


def validate_card(raw: Dict[str, Any]) -> Tuple[List[str], List[str]]:
    """(errors, warnings). Errors make the loader skip the card."""
    errors: List[str] = []
    warnings: List[str] = []
    for f in REQUIRED_FIELDS:
        if f not in raw:
            errors.append(f"missing field {f}")
    if errors:
        return errors, warnings
    if raw["kind"] not in KINDS:
        errors.append(f"bad kind {raw['kind']!r}")
    if raw["status"] not in STATUSES:
        errors.append(f"bad status {raw['status']!r}")
    if raw["text_origin"] != "own":
        errors.append("text_origin must be 'own'")
    if raw["language"] != "en":
        errors.append("language must be 'en'")
    if not isinstance(raw["version"], int) or raw["version"] < 1:
        errors.append("version must be a positive integer")
    if raw["status"] == "reviewed" and not (raw["reviewed_by"] and raw["reviewed_at"]):
        errors.append("a reviewed card needs reviewed_by and reviewed_at")
    if not isinstance(raw["applies_to"], list) or not raw["applies_to"]:
        errors.append("applies_to must be a non-empty list")
    bands = raw["how_to_read"].get("bands") if isinstance(raw["how_to_read"], dict) else None
    if bands is None:
        errors.append("how_to_read.bands missing")
        return errors, warnings
    banned = find_banned_any_form(Card(raw).all_text())
    if banned:
        errors.append(f"banned wording in card text: {sorted(set(banned))}")
    if raw["kind"] == "score":
        ids = {b.get("band_id"): b for b in bands}
        for need in ("red", "amber", "green"):
            if need not in ids:
                errors.append(f"score card lacks band {need}")
        if not errors:
            if not (ids["red"]["min"] <= -100 and ids["red"]["max"] < 40
                    and ids["amber"]["min"] >= 39 and ids["amber"]["max"] == 65
                    and ids["green"]["min"] == 66 and ids["green"]["max"] >= 100):
                errors.append("score bands do not match platform rule 2 (Red under 40, Amber 41-65, Green 66-100)")
    for f in TEXT_FIELDS:
        if len(_SENTENCE_END_RE.findall(str(raw.get(f, "")))) > 2:
            warnings.append(f"{f} has more than two sentences")
    if raw["status"] == "retired" and raw["applies_to"]:
        warnings.append("retired card still lists applies_to keys")
    return errors, warnings


def select_band(card: Card, value: Any) -> Optional[Dict[str, Any]]:
    """The band of `card` that `value` falls in, or None. Score cards band the rounded value
    (65.6 -> 66 -> Green), as the apps do."""
    bands = card.bands
    if not bands:
        return None
    if isinstance(value, str):
        for b in bands:
            if b.get("match_text") and b["match_text"].lower() == value.strip().lower():
                return b
        try:
            value = float(value)
        except ValueError:
            return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or (isinstance(value, float) and math.isnan(value)):
        return None
    v = float(value)
    if card.raw["how_to_read"].get("rounded"):
        v = math.floor(v + 0.5)
    for b in bands:
        if b.get("match_text"):
            continue
        lo = b.get("min")
        hi = b.get("max")
        if (lo is None or v >= lo) and (hi is None or v <= hi):
            return b
    return None


@dataclass
class CardMatch:
    cards: List[Dict[str, Any]] = field(default_factory=list)          # attached cards (state.cards)
    missing_cards: List[Dict[str, Any]] = field(default_factory=list)  # {field, tool, count}
    fact_card_ids: Dict[str, List[str]] = field(default_factory=dict)


class CardLibrary:
    def __init__(self, cards: Sequence[Card], errors: Sequence[Tuple[str, str]] = (), warnings: Sequence[Tuple[str, str]] = (),
                 version: str = "none", matchable: Iterable[str] = ("reviewed",)):
        self.cards: List[Card] = list(cards)
        self.errors: List[Tuple[str, str]] = list(errors)
        self.warnings: List[Tuple[str, str]] = list(warnings)
        self.version = version
        self.matchable: Set[str] = set(matchable)

    @classmethod
    def load(cls, directory: str = DEFAULT_CARD_DIR, matchable: Iterable[str] = ("reviewed",)) -> "CardLibrary":
        cards: List[Card] = []
        errors: List[Tuple[str, str]] = []
        warnings: List[Tuple[str, str]] = []
        digest = hashlib.sha1()
        if os.path.isdir(directory):
            for name in sorted(os.listdir(directory)):
                if not name.endswith(".json"):
                    continue
                path = os.path.join(directory, name)
                try:
                    with open(path, "rb") as f:
                        blob = f.read()
                    digest.update(name.encode() + b"\0" + blob)
                    raw = json.loads(blob.decode("utf-8"))
                    errs, warns = validate_card(raw)
                except Exception as e:  # unreadable or invalid file: skip, never crash startup
                    errors.append((path, f"unreadable: {type(e).__name__}"))
                    logger.error("explainer card skipped (unreadable): %s", path)
                    continue
                warnings.extend((path, w) for w in warns)
                if errs:
                    errors.append((path, "; ".join(errs)))
                    logger.error("explainer card skipped (invalid): %s: %s", path, "; ".join(errs))
                    continue
                cards.append(Card(raw, path))
        else:
            logger.error("explainer card directory missing: %s", directory)
        ids = [c.card_id for c in cards]
        for dup in {i for i in ids if ids.count(i) > 1}:
            errors.append((directory, f"duplicate card_id {dup}"))
        return cls(cards, errors, warnings, digest.hexdigest()[:12], matchable)

    # ------------------------------------------------------------------ matching
    def _usable(self) -> List[Card]:
        return [c for c in self.cards if c.status in self.matchable]

    @staticmethod
    def _selector_matches(sel: Dict[str, Any], fact: Fact, ctx: Set[str]) -> bool:
        if "context" in sel:
            return False
        if "status" in sel:
            return sel["status"] == fact.status
        if sel.get("tool") not in (None, "*", fact.tool):
            return False
        if "field" in sel and sel["field"] != fact.field:
            return False
        return "field" in sel or "tool" in sel

    def match(self, facts: Sequence[Fact], context: Iterable[str] = ()) -> CardMatch:
        """Attach the right card to each fact (annotate). `context` names generic cards to attach:
        "always", "horizon", "has_as_of" (added automatically when any fact has an as-of date)."""
        ctx = set(context)
        if any(f.as_of for f in facts):
            ctx.add("has_as_of")
        ctx.add("always")
        usable = self._usable()
        out = CardMatch()
        attached: Dict[str, Dict[str, Any]] = {}
        field_covered: Set[str] = set()

        def attach(card: Card, fact: Optional[Fact]) -> None:
            entry = attached.setdefault(card.card_id, {
                "card_id": card.card_id, "name": card.name, "version": card.raw["version"], "status": card.status,
                "what_it_is": card.raw["what_it_is"], "usually_implies": card.raw["usually_implies"],
                "would_change_it": card.raw["would_change_it"], "common_mistake": card.raw["common_mistake"],
                "bands": [{"band_id": b.get("band_id"), "range_text": b.get("range_text", "")} for b in card.bands],
                "short_meaning": card.raw.get("short_meaning", ""),
                "plain_readings": {b.get("band_id"): b.get("plain_reading", "") for b in card.bands if b.get("plain_reading")},
                "fact_readings": [],
            })
            if fact is not None:
                # A fact under review has no reliable reading: the card still attaches (so the answer can
                # explain the term and the review label) but with no band, never "Green band ..." text.
                band = None if fact.status == "under_review" else select_band(card, fact.value)
                entry["fact_readings"].append({
                    "fact_id": fact.id, "band_id": band.get("band_id") if band else None,
                    "range_text": band.get("range_text") if band else None,
                    "reading": band.get("reading") if band else None,
                })
                out.fact_card_ids.setdefault(fact.id, []).append(card.card_id)

        for card in usable:
            for sel in card.raw["applies_to"]:
                if "context" in sel:
                    if sel["context"] in ctx:
                        attach(card, None)
                    continue
                for fact in facts:
                    if self._selector_matches(sel, fact, ctx):
                        attach(card, fact)
                        if "field" in sel:
                            field_covered.add(fact.id)

        missing: Dict[Tuple[str, str], int] = {}
        for fact in facts:
            if fact.id not in field_covered:
                missing[(fact.tool, fact.field)] = missing.get((fact.tool, fact.field), 0) + 1
        out.cards = list(attached.values())
        out.missing_cards = [{"tool": t, "field": f, "count": n} for (t, f), n in sorted(missing.items())]
        return out

    # ------------------------------------------------------------------ education
    def find_topic(self, text: str, limit: int = 3, statuses: Optional[Iterable[str]] = None) -> List[Card]:
        """v1 education matching (E5): card name, aliases and field names; no vectors. `statuses` widens the cards
        considered (education mode passes reviewed + draft: a draft card is still Finwerse's own text, and the answer
        says it is draft); the default is the matchable set (reviewed only)."""
        t = re.sub(r"[^a-z0-9 ]+", " ", text.lower())
        words = set(t.split())
        scored: List[Tuple[int, Card]] = []
        allowed = set(statuses) if statuses is not None else self.matchable
        for card in [c for c in self.cards if c.status in allowed]:
            best = 0
            keys = [card.name.lower()] + [a.lower() for a in card.raw["aliases"]]
            for k in keys:
                kk = re.sub(r"[^a-z0-9 ]+", " ", k).strip()
                if not kk:
                    continue
                if re.search(rf"(?<![a-z0-9]){re.escape(kk)}(?![a-z0-9])", t):
                    best = max(best, 10 + len(kk.split()))
                elif kk in words:
                    best = max(best, 5)
            if best:
                scored.append((best, card))
        scored.sort(key=lambda p: (-p[0], p[1].card_id))
        return [c for _, c in scored[:limit]]

    def related(self, limit: int = 3) -> List[Card]:
        return [c for c in self._usable() if c.raw["kind"] in ("signal", "score", "term")][:limit]

    def reference_numbers(self, card_ids: Iterable[str]) -> List[str]:
        """Text of the attached cards, so band cut-offs and window lengths they state are not
        reported by the verifier as numbers missing from the facts."""
        wanted = set(card_ids)
        return [c.all_text() for c in self.cards if c.card_id in wanted]
