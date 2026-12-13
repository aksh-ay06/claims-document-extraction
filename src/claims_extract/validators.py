"""Deterministic checks: one value's format, and arithmetic/logic across fields.

Cross checks name every field they involve. A failing check makes all of them suspect; a passing
*strong* check (arithmetic that would rarely balance by chance) vouches for all of them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from .schemas import LINE_PATH, line_indexes

# Member ID formats of the (fictional) plans in the synthetic data. In production this is payer config.
MEMBER_ID_PATTERNS = {
    "Pinecrest Health Plan": r"PCH\d{9}",
    "Lakeview Mutual": r"LKV-\d{8}",
    "Northgate Care": r"NG\d{2}[A-Z]\d{6}",
}


def luhn_ok(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def npi_valid(npi: str) -> bool:
    """CMS NPI check digit: Luhn over the 10 digits prefixed with 80840."""
    return bool(re.fullmatch(r"\d{10}", npi)) and luhn_ok("80840" + npi)


def npi_check_digit(first9: str) -> str:
    for d in "0123456789":
        if npi_valid(first9 + d):
            return d
    raise AssertionError("unreachable")


def format_ok(kind: str, value: str | None) -> bool:
    """The canonical value has the right shape for its kind. None is checked elsewhere."""
    if value is None:
        return True
    match kind:
        case "npi":
            return npi_valid(value)
        case "member_id":
            return any(re.fullmatch(p, value) for p in MEMBER_ID_PATTERNS.values())
        case "date":
            return 1900 <= date.fromisoformat(value).year <= 2035
        case "money":
            return Decimal(value) >= 0
        case "int":
            return 0 < int(value) < 1000
        case "pos":
            return value in POS_CODES
        case "name":
            return bool(re.fullmatch(r"[A-Z' -]+, [A-Z' -]+", value))
        case _:
            return True  # the normalizer already enforced the shape (EIN, ICD, HCPCS, ...)


# CMS place-of-service codes that appear on professional and DME claims (subset).
POS_CODES = {"01", "02", "03", "04", "10", "11", "12", "13", "14", "15", "19", "20", "21", "22",
             "23", "24", "31", "32", "33", "34", "41", "42", "49", "50", "53", "65", "71", "72",
             "81", "99"}


@dataclass(frozen=True)
class Check:
    name: str
    fields: tuple[str, ...]
    ok: bool
    strong: bool  # a pass is evidence the fields are right, not just "not obviously wrong"


def _dec(v: str | None) -> Decimal | None:
    return Decimal(v) if v is not None else None


def cross_checks(doc_type: str, values: dict[str, str | None]) -> list[Check]:
    """Checks whose inputs are all present. A check with a missing input is skipped."""
    out: list[Check] = []
    idx = line_indexes({p: v for p, v in values.items() if v is not None})
    lp = lambda i, f: f"lines[{i}].{f}"  # noqa: E731

    if doc_type == "claim":
        charges = [values.get(lp(i, "charge")) for i in idx]
        total = values.get("total_charge")
        if idx and total is not None and all(c is not None for c in charges):
            ok = sum(map(Decimal, charges)) == Decimal(total)
            out.append(Check("charges_sum_to_total", ("total_charge", *[lp(i, "charge") for i in idx]), ok, True))
        dob = values.get("patient_dob")
        for i in idx:
            dos = values.get(lp(i, "date_of_service"))
            if dob and dos:
                out.append(Check(f"dob_before_dos[{i}]", ("patient_dob", lp(i, "date_of_service")), dob < dos, False))
        dx = values.get("diagnosis_codes")
        for i in idx:
            ptr = values.get(lp(i, "dx_pointer"))
            if dx and ptr:
                n = len(dx.split(","))
                ok = all(ord(c) - ord("A") < n for c in ptr)
                out.append(Check(f"pointer_in_range[{i}]", (lp(i, "dx_pointer"), "diagnosis_codes"), ok, False))

    elif doc_type == "invoice":
        for i in idx:
            q, u, a = values.get(lp(i, "quantity")), values.get(lp(i, "unit_price")), values.get(lp(i, "amount"))
            if q and u and a:
                ok = (int(q) * Decimal(u)).quantize(Decimal("0.01")) == Decimal(a)
                # With quantity 1 the check only says unit price == amount, which a row read off by
                # one column also satisfies; it vouches for nothing.
                out.append(Check(f"line_math[{i}]", (lp(i, "quantity"), lp(i, "unit_price"), lp(i, "amount")),
                                 ok, int(q) > 1))
        amounts = [values.get(lp(i, "amount")) for i in idx]
        sub = values.get("subtotal")
        if idx and sub is not None and all(a is not None for a in amounts):
            ok = sum(map(Decimal, amounts)) == Decimal(sub)
            out.append(Check("lines_sum_to_subtotal", ("subtotal", *[lp(i, "amount") for i in idx]), ok, True))
        total = values.get("total")
        if sub is not None and total is not None:
            tax = values.get("tax")
            ok = Decimal(sub) + (_dec(tax) or Decimal(0)) == Decimal(total)
            fields = ("subtotal", "tax", "total") if tax is not None else ("subtotal", "total")
            out.append(Check("subtotal_plus_tax_is_total", fields, ok, True))
        inv, due = values.get("invoice_date"), values.get("due_date")
        if inv and due:
            out.append(Check("due_on_or_after_invoice", ("invoice_date", "due_date"), due >= inv, False))
        # A row can balance and still sit at the wrong index (a row the reader skipped shifts the
        # rest). Row arithmetic vouches for a line only when the lines also add up to the subtotal.
        if not any(c.name == "lines_sum_to_subtotal" and c.ok for c in out):
            out = [Check(c.name, c.fields, c.ok, False) if c.name.startswith("line_math") else c for c in out]
    return out


def checks_by_field(checks: list[Check]) -> dict[str, list[Check]]:
    out: dict[str, list[Check]] = {}
    for c in checks:
        for f in c.fields:
            out.setdefault(f, []).append(c)
    return out


def required_line_paths_missing(doc_type: str, values: dict) -> bool:
    return not any(LINE_PATH.match(p) for p, v in values.items() if v is not None)
