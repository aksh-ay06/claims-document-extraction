"""Field confidence from checks we can run ourselves, not from a model's opinion of itself.

- HIGH: right format, printed on the page, and vouched for by a strong cross check (arithmetic)
  or by an independent extractor reading the same value (agreement is applied in cascade.py).
- MEDIUM: right format and printed on the page, nothing against it, nothing for it. A wrong-but-
  plausible pick (the referring NPI, the date of birth) lands here, which is why one source at
  MEDIUM is not enough to accept a field in the cascade.
- LOW: missing, unparseable, wrong format, not on the page, ambiguous, or a failed cross check.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from enum import IntEnum

from .generate import MONTH_NAMES
from .schemas import is_optional, kind_of
from .validators import checks_by_field, cross_checks, format_ok


class Level(IntEnum):
    LOW = 0
    MEDIUM = 1
    HIGH = 2


@dataclass
class Assessment:
    value: str | None
    level: Level
    reasons: list[str] = field(default_factory=list)  # what's against it
    support: list[str] = field(default_factory=list)  # what's for it


# Map OCR-confusable characters to one class on both sides, so a value read as "1204567893" is
# found on a page that says "12O4567B93".
CANON = str.maketrans({"O": "0", "D": "0", "Q": "0", "L": "1", "I": "1", "|": "1", "!": "1",
                       "S": "5", "B": "8", "Z": "2", "G": "6"})
SEP = r"[\s.,/\-:$']*"


def canon(s: str) -> str:
    return s.upper().translate(CANON)


def found(token: str, ctext: str) -> bool:
    chars = [re.escape(c) for c in canon(token) if c.isalnum()]
    if not chars:
        return False
    return re.search(r"(?<![0-9A-Z])" + SEP.join(chars) + r"(?![0-9A-Z])", ctext) is not None


def date_renderings(iso: str) -> list[str]:
    x = date.fromisoformat(iso)
    m, d, y, yy = x.month, x.day, x.year, x.year % 100
    month = MONTH_NAMES[m - 1].upper()
    return [f"{m:02d}{d:02d}{y}", f"{m:02d}{d:02d}{yy:02d}", f"{y}{m:02d}{d:02d}", f"{m}/{d}/{y}",
            f"{month} {d} {y}", f"{month[:3]} {d} {y}"]


def evidence_ok(kind: str, value: str, text: str) -> bool:
    """Is this value printed on the page (allowing OCR swaps and formatting differences)?"""
    ct = canon(text)
    match kind:
        case "date":
            return any(found(r, ct) for r in date_renderings(value))
        case "name":
            return all(found(t, ct) for t in re.split(r"[ ,'-]+", value) if t)
        case "org" | "text":
            tokens = re.findall(r"[A-Z0-9]+", value)
            hits = sum(found(t, ct) for t in tokens)
            return bool(tokens) and hits >= 0.8 * len(tokens)
        case "icd_list":
            return all(found(c, ct) for c in value.split(","))
        case "sex":
            return found(value, ct) or found({"M": "MALE", "F": "FEMALE"}.get(value, value), ct)
        case _:
            return found(value, ct)


def assess(doc_type: str, text: str, values: dict[str, str | None], *,
           absent: set[str] = frozenset(), unparseable: set[str] = frozenset(),
           ambiguous: set[str] = frozenset()) -> dict[str, Assessment]:
    """Assess every path in `values` on its own and against the other values in the same set."""
    present = {p: v for p, v in values.items() if v is not None}
    by_field = checks_by_field(cross_checks(doc_type, present))
    out: dict[str, Assessment] = {}
    for path, value in values.items():
        if value is None:
            if path in unparseable:
                out[path] = Assessment(None, Level.LOW, ["unparseable"])
            elif path in absent and is_optional(doc_type, path):
                out[path] = Assessment(None, Level.MEDIUM, [], ["read_as_absent"])
            else:
                out[path] = Assessment(None, Level.LOW, ["missing"])
            continue
        kind = kind_of(doc_type, path)
        reasons, support = [], []
        if not format_ok(kind, value):
            reasons.append(f"bad_format:{kind}")
        if not evidence_ok(kind, value, text):
            reasons.append("not_on_page")
        if path in ambiguous:
            reasons.append("ambiguous_match")
        for check in by_field.get(path, []):
            if not check.ok:
                reasons.append(check.name)
            elif check.strong:
                support.append(check.name)
        level = Level.LOW if reasons else (Level.HIGH if support else Level.MEDIUM)
        out[path] = Assessment(value, level, reasons, support)
    return out
