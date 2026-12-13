"""The extraction strategies, the cascade among them.

- rules / cheap / strong: one source; a field is accepted when it verifies at MEDIUM or better.
- cascade: rules -> cheap model (only if a field is unresolved) -> strong model (only if a field
  is still unresolved; it reads the whole page, and only its readings of the open fields count)
  -> review. A field is accepted at each step when a strong cross check vouches for it (HIGH) or
  when two sources read the same verified value. `cascade-lenient` also accepts the strong model's
  verified MEDIUM reading on its own, trading silent errors for less review.
- cascade-rows: the cascade, but a service line whose amount is vouched for by the document's
  total check (every row's amount adds up to the printed total) is taken as read in the right
  place, and the cheap model's verified MEDIUM readings of that row's other fields are accepted
  when no other tier read them (DECISIONS #11). A disagreement still goes to the strong model.
- cascade-resolve: the first design. The strong model gets only the open fields, with the earlier
  readings and the failed checks. Kept for comparison: its request is mostly uncached, and it cost
  more per call than a full read (DECISIONS #9).
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field

from . import rules as rules_tier
from .llm import CHEAP, EXTRACT_PROMPT, RESOLVE_PROMPT, STRONG, CallResult, Caller, Tier, system_prompt
from .normalize import normalize
from .schemas import (LINE_PATH, OUTPUT_MODELS, ResolveOut, expected_paths, help_for, is_optional,
                      kind_of, line_indexes, output_to_raw, to_model)
from .verify import Assessment, Level, assess, canon, found

STRATEGIES = ("rules", "cheap", "strong", "cascade", "cascade-lenient", "cascade-rows", "cascade-resolve")
# The money field of each service line, and the total check that vouches for every row at once.
ROW_ANCHOR = {"claim": ("charge", "charges_sum_to_total"), "invoice": ("amount", "lines_sum_to_subtotal")}
MISSING = object()  # the source has no reading for this path


@dataclass
class Reading:
    """One source's normalized values, and which Nones mean "not on the page"."""
    source: str
    values: dict[str, str | None] = field(default_factory=dict)
    absent: set[str] = field(default_factory=set)
    unparseable: set[str] = field(default_factory=set)
    ambiguous: set[str] = field(default_factory=set)
    evidence: dict[str, str | None] = field(default_factory=dict)

    def get(self, path: str):
        return self.values.get(path, MISSING)


@dataclass
class FieldResult:
    path: str
    value: str | None
    status: str  # accepted | review
    source: str | None  # which tier's value this is
    level: str
    reasons: list[str]
    support: list[str]
    candidates: dict[str, str | None]


@dataclass
class ExtractionResult:
    doc_id: str
    doc_type: str
    strategy: str
    fields: dict[str, FieldResult]
    calls: list[CallResult]
    latency_ms: float
    schema_valid: bool = False
    schema_error: str | None = None

    @property
    def values(self) -> dict[str, str | None]:
        return {p: f.value for p, f in self.fields.items()}

    @property
    def review_paths(self) -> list[str]:
        return [p for p, f in self.fields.items() if f.status == "review"]

    @property
    def cost_usd(self) -> float:
        return sum(c.cost_usd for c in self.calls)

    @property
    def tiers_called(self) -> list[str]:
        return [c.tier for c in self.calls]

    def to_dict(self) -> dict:
        return {"doc_id": self.doc_id, "doc_type": self.doc_type, "strategy": self.strategy,
                "fields": {p: asdict(f) for p, f in self.fields.items()},
                "calls": [c.to_dict() for c in self.calls], "latency_ms": round(self.latency_ms, 1),
                "cost_usd": round(self.cost_usd, 6), "review_paths": self.review_paths,
                "schema_valid": self.schema_valid, "schema_error": self.schema_error}


def rules_reading(doc_type: str, text: str) -> Reading:
    r = rules_tier.extract(doc_type, text)
    unparseable = {p for p, v in r.values.items() if v is None and p not in r.absent}
    return Reading("rules", dict(r.values), set(r.absent), unparseable, set(r.ambiguous))


def model_reading(source: str, doc_type: str, raw: dict[str, object]) -> Reading:
    out = Reading(source)
    for path, value in raw.items():
        if value == [] or value is None:
            out.values[path] = None
            out.absent.add(path)
            continue
        out.values[path] = normalize(kind_of(doc_type, path), value)
        if out.values[path] is None:
            out.unparseable.add(path)
    return out


def agree(doc_type: str, path: str, a: Reading, b: Reading) -> bool:
    va, vb = a.get(path), b.get(path)
    if va is MISSING or vb is MISSING:
        return False
    if va is None or vb is None:  # both say "not on the page", for a field that may be blank
        return (va is None and vb is None and path in a.absent and path in b.absent
                and is_optional(doc_type, path))
    return va == vb


class Pipeline:
    def __init__(self, caller: Caller | None = None, cheap: Tier = CHEAP, strong: Tier = STRONG):
        self.caller, self.cheap, self.strong = caller, cheap, strong

    def run(self, doc_id: str, doc_type: str, text: str, strategy: str = "cascade") -> ExtractionResult:
        if strategy not in STRATEGIES:
            raise ValueError(f"unknown strategy {strategy!r}; one of {STRATEGIES}")
        if strategy != "rules" and self.caller is None:
            raise ValueError(f"strategy {strategy!r} needs a model caller")
        t0 = time.perf_counter()
        calls: list[CallResult] = []
        if strategy == "rules":
            fields = self._single(doc_type, text, rules_reading(doc_type, text))
        elif strategy in ("cheap", "strong"):
            tier = self.cheap if strategy == "cheap" else self.strong
            reading = self._extract(tier, doc_id, doc_type, text, calls)
            fields = self._single(doc_type, text, reading)
        else:
            fields = self._cascade(doc_id, doc_type, text, calls, lenient=strategy == "cascade-lenient",
                                   targeted=strategy == "cascade-resolve", rows=strategy == "cascade-rows")
        local_ms = (time.perf_counter() - t0) * 1000 - sum(c.latency_ms for c in calls if not c.from_cassette)
        result = ExtractionResult(doc_id, doc_type, strategy, fields, calls,
                                  max(local_ms, 0) + sum(c.latency_ms for c in calls))
        _, result.schema_error = to_model(doc_type, result.values)
        result.schema_valid = result.schema_error is None
        return result

    # -- one source ------------------------------------------------------------------------------

    def _single(self, doc_type: str, text: str, reading: Reading) -> dict[str, FieldResult]:
        paths = expected_paths(doc_type, reading.values)
        values = {p: reading.values.get(p) for p in paths}  # no reading -> None, assessed as missing
        assessed = assess(doc_type, text, values, absent=reading.absent, unparseable=reading.unparseable,
                          ambiguous=reading.ambiguous)
        out = {}
        for p in paths:
            a = assessed[p]
            status = "accepted" if a.level >= Level.MEDIUM else "review"
            out[p] = _result(p, a, status, reading.source, {reading.source: reading.values.get(p)})
        return out

    # -- cascade ---------------------------------------------------------------------------------

    def _cascade(self, doc_id: str, doc_type: str, text: str, calls: list[CallResult],
                 lenient: bool, targeted: bool = False, rows: bool = False) -> dict[str, FieldResult]:
        r0 = rules_reading(doc_type, text)
        a0 = assess(doc_type, text, r0.values, absent=r0.absent, unparseable=r0.unparseable,
                    ambiguous=r0.ambiguous)
        decided: dict[str, FieldResult] = {}
        for p, a in a0.items():
            if a.level == Level.HIGH:
                decided[p] = _result(p, a, "accepted", "rules", {"rules": a.value})
        latest: dict[str, Assessment] = dict(a0)
        readings = [r0]
        paths = expected_paths(doc_type, r0.values)
        if all(p in decided for p in paths):
            return {p: decided[p] for p in paths}

        # Tier 1: the cheap model reads the whole page.
        r1 = self._extract(self.cheap, doc_id, doc_type, text, calls)
        readings.append(r1)
        paths = expected_paths(doc_type, r0.values, r1.values)
        merged = {**{p: r1.values.get(p) for p in paths}, **{p: f.value for p, f in decided.items()}}
        a1 = assess(doc_type, text, merged, absent=r1.absent, unparseable=r1.unparseable)
        latest.update({p: a for p, a in a1.items() if p not in decided})
        for p in paths:
            if p in decided:
                continue
            a = a1[p]
            if a.level >= Level.MEDIUM and agree(doc_type, p, r0, r1):
                a.support.append("rules_and_cheap_agree")
                decided[p] = _result(p, a, "accepted", "cheap", _cands(p, readings))
            elif a.level == Level.HIGH:
                decided[p] = _result(p, a, "accepted", "cheap", _cands(p, readings))
        if rows:
            money, total_check = ROW_ANCHOR[doc_type]
            anchored = {i for i in line_indexes(paths)
                        if total_check in (decided.get(f"lines[{i}].{money}") or _NO).support}
            for p in paths:
                m = LINE_PATH.match(p)
                if p in decided or not m or int(m.group(1)) not in anchored or a1[p].level != Level.MEDIUM:
                    continue
                if r0.get(p) is not MISSING:
                    continue  # the rules read this field and disagreed: that is for the strong model
                a = a1[p]
                a.support.append("row_vouched_by_total")
                decided[p] = _result(p, a, "accepted", "cheap", _cands(p, readings))
        todo = [p for p in paths if p not in decided]
        if not todo:
            return {p: decided[p] for p in paths}

        # Tier 2: the strong model. A full read of the page reuses the cached system prompt, so it
        # costs less than a targeted request; only its readings of the open fields are used.
        if targeted:
            r2 = self._resolve(doc_id, doc_type, text, todo, readings, latest, calls)
        else:
            r2 = self._extract(self.strong, doc_id, doc_type, text, calls)
            new = [p for p in expected_paths(doc_type, r0.values, r1.values, r2.values) if p not in paths]
            paths += new  # a line item only the strong model found
            todo += new
            merged.update({p: None for p in new})
        merged2 = {**{p: (r2.values.get(p) if p in r2.values else merged.get(p)) for p in paths},
                   **{p: f.value for p, f in decided.items()}}
        a2 = assess(doc_type, text, merged2, absent=r2.absent, unparseable=r2.unparseable)
        ctext = canon(text)
        for p in todo:
            if p not in r2.values:
                continue
            a = a2[p]
            quote = r2.evidence.get(p)
            if a.value is not None and quote and not found(quote, ctext):
                a.reasons.append("quote_not_on_page")
                a.level = Level.LOW
            latest[p] = a
            agrees_prior = any(agree(doc_type, p, r, r2) for r in readings)
            cands = _cands(p, readings + [r2])
            if a.level >= Level.MEDIUM and agrees_prior:
                a.support.append("agrees_with_earlier_tier")
                decided[p] = _result(p, a, "accepted", "strong", cands)
            elif a.level == Level.HIGH or (lenient and a.level == Level.MEDIUM):
                decided[p] = _result(p, a, "accepted", "strong", cands)
        readings.append(r2)

        out = {}
        for p in paths:
            if p in decided:
                out[p] = decided[p]
                continue
            best = next(((r.source, r.get(p)) for r in reversed(readings)
                         if r.get(p) is not MISSING and r.get(p) is not None), (None, None))
            a = latest.get(p) or Assessment(None, Level.LOW, ["missing"])
            out[p] = FieldResult(p, best[1], "review", best[0], a.level.name, list(a.reasons),
                                 list(a.support), _cands(p, readings))
        return out

    # -- model calls -----------------------------------------------------------------------------

    def _extract(self, tier: Tier, doc_id: str, doc_type: str, text: str, calls: list) -> Reading:
        call = self.caller(tier, EXTRACT_PROMPT, system_prompt(EXTRACT_PROMPT, doc_type),
                           f"<document>\n{text}\n</document>", OUTPUT_MODELS[doc_type], doc_id=doc_id)
        calls.append(call)
        if call.data is None:
            return Reading(tier.name)
        return model_reading(tier.name, doc_type, output_to_raw(doc_type, call.data))

    def _resolve(self, doc_id: str, doc_type: str, text: str, todo: list[str], readings: list[Reading],
                 latest: dict[str, Assessment], calls: list) -> Reading:
        asks = []
        for p in todo:
            cands = {("cheap_model" if r.source == "cheap" else r.source):
                     ("(no reading)" if r.get(p) is MISSING else r.get(p)) for r in readings}
            asks.append({"path": p, "field": help_for(doc_type, p), "candidates": cands,
                         "failed_checks": latest[p].reasons if p in latest else ["missing"]})
        user = (f"<document>\n{text}\n</document>\n\n<fields>\n{json.dumps(asks, indent=1)}\n</fields>")
        call = self.caller(self.strong, RESOLVE_PROMPT, system_prompt(RESOLVE_PROMPT, doc_type), user,
                           ResolveOut, doc_id=doc_id)
        calls.append(call)
        out = Reading("strong")
        if call.data is None:
            return out
        wanted = set(todo)
        for item in call.data.get("fields", []):
            p = item.get("path")
            if p not in wanted or p in out.values:
                continue  # paths we didn't ask about are ignored
            value = item.get("value")
            if value is None:
                out.values[p] = None
                out.absent.add(p)
            else:
                out.values[p] = normalize(kind_of(doc_type, p), value)
                if out.values[p] is None:
                    out.unparseable.add(p)
            out.evidence[p] = item.get("evidence")
        return out


class _NoField:
    support: list = []


_NO = _NoField()


def _cands(path: str, readings: list[Reading]) -> dict[str, str | None]:
    return {r.source: r.get(path) for r in readings if r.get(path) is not MISSING}


def _result(path: str, a: Assessment, status: str, source: str | None, cands: dict) -> FieldResult:
    return FieldResult(path, a.value, status, source, a.level.name, list(a.reasons), list(a.support), cands)
