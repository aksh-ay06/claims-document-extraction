"""Tier 0: label-anchored regexes for the layouts we know (A, B, C). Free and fast, and brittle:
an OCR error inside a label means no match, and an unseen layout matches almost nothing.

Output per path:
- a canonical value: the label matched and its value parsed;
- None with the path in `absent`: the layout shows the field is blank or missing;
- path not in `values`: the rules have no opinion.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .normalize import normalize
from .schemas import LINE, kind_of

END = r"(?=[ \t]{2,}|[ \t]*$)"  # free text runs to a double space (merged lines) or end of line

HEADER_PATTERNS: dict[str, dict[str, list[str]]] = {
    "claim": {
        "member_id": [r"INSURED'S I\.D\. NUMBER[ \t]+(?P<v>\S+)", r"^Member ID:[ \t]*(?P<v>\S+)",
                      r"\bINS ID[ \t]+(?P<v>\S+)"],
        "patient_name": [r"PATIENT'S NAME \(Last Name, First Name\)[ \t]+(?P<v>[^\n]+?)" + END,
                         r"^Patient:[ \t]*(?P<v>[^\n]+?)" + END,
                         r"PT NAME \(L F\)[ \t]+(?P<last>\S+)[ \t]+(?P<first>\S+)"],
        "patient_dob": [r"PATIENT'S BIRTH DATE[ \t]+(?P<v>\S+ \S+ \S+)", r"^DOB:[ \t]*(?P<v>\S+)",
                        r"\bDOB[ \t]+(?P<v>\S+)"],
        "patient_sex": [r"\bSEX[ \t]+(?P<v>[MF])\b", r"\bSex:[ \t]*(?P<v>Male|Female)\b", r"\bSX[ \t]+(?P<v>[MF])\b"],
        "group_number": [r"INSURED'S POLICY GROUP OR FECA NUMBER(?:[ \t]+(?P<v>\S+))?[ \t]*$",
                         r"^Group #:(?:[ \t]*(?P<v>\S+))?[ \t]*$", r"\bGRP[ \t]+(?P<v>\S+)"],
        "patient_account_no": [r"PATIENT'S ACCOUNT NO\.(?:[ \t]+(?P<v>\S+))?[ \t]*$",
                               r"^Account:(?:[ \t]*(?P<v>\S+))?[ \t]*$", r"\bACCT[ \t]+(?P<v>\S+)"],
        "diagnosis_codes": [r"ICD Ind\. 0[ \t]*\n(?P<v>[^\n]+)", r"^Diagnoses:[ \t]*(?P<v>[^\n]+)",
                            r"^DX:[ \t]*(?P<v>[^\n]+?)" + END],
        "billing_provider_name": [r"BILLING PROVIDER INFO & PH #[ \t]+(?P<v>[^\n]+?)" + END,
                                  r"^Billing provider:[ \t]*(?P<v>[^\n]+?)" + END,
                                  r"BILL PROV (?P<v>.+?) NPI "],
        "billing_npi": [r"BILLING PROVIDER INFO & PH #[^\n]*\n[ \t]*a\.[ \t]*(?P<v>\S+)",
                        r"^Billing NPI:[ \t]*(?P<v>\S+)", r"BILL PROV .+? NPI (?P<v>\S+)"],
        "tax_id": [r"FEDERAL TAX I\.D\. NUMBER[ \t]+(?P<v>\S+)", r"^TIN:[ \t]*(?P<v>\S+)",
                   r"\bTAX ID (?P<v>\S+)"],
        "total_charge": [r"TOTAL CHARGE[ \t]+\$[ \t]*(?P<v>\S+ \S{2})\b", r"^Total billed:[ \t]*(?P<v>\S+)",
                         r"\bTOT CHG (?P<v>\S+)"],
    },
    "invoice": {
        "vendor_name": [r"\A[ \t]*(?P<v>[^\n]+?)[ \t]*\n(?:Tax ID:|INVOICE\n)",
                        r"^(?P<v>[^|\n]+?) \| (?:EIN|Inv No\.)", r"FAX FROM (?P<v>.+?)(?:  FED ID|[ \t]*$)"],
        "vendor_tax_id": [r"^Tax ID:[ \t]*(?P<v>\S+)", r"\| EIN (?P<v>\S+)", r"FED ID (?P<v>\S+)"],
        "invoice_number": [r"Invoice #:[ \t]*(?P<v>\S+)", r"Inv No\. (?P<v>\S+)", r"INVOICE NO (?P<v>\S+)"],
        "invoice_date": [r"Invoice Date:[ \t]*(?P<v>[A-Za-z]+ \S+,? \S+)", r"\| Date (?P<v>\S+)",
                         r"DATED (?P<v>\S+)"],
        "due_date": [r"Due Date:[ \t]*(?P<v>[A-Za-z]+ \S+,? \S+)", r"\| Due (?P<v>\S+)", r"PAY BY (?P<v>\S+)"],
        "bill_to": [r"^Bill To:[ \t]*(?P<v>[^\n]+?)" + END, r"^Customer:[ \t]*(?P<v>[^\n]+?)" + END,
                    r"SHIP/BILL (?P<v>[^\n]+?)" + END],
        "subtotal": [r"^Subtotal:[ \t]*(?P<v>\S+)", r"^Sub (?P<v>\S+)", r"SUBTOTAL (?P<v>\S+)"],
        "tax": [r"^Tax:[ \t]*(?P<v>\S+)", r"  Tax (?P<v>\S+)", r"SALES TAX (?P<v>\S+)"],
        "total": [r"^Total Due:[ \t]*(?P<v>\S+)", r"  TOTAL (?P<v>\S+)", r"BALANCE DUE (?P<v>\S+)"],
    },
}

# Field is absent when the anchor matches but none of the field's patterns did (template knowledge:
# e.g. layout C prints GRP only when there is a group number).
ABSENT_IF_ANCHOR: dict[str, dict[str, str]] = {
    "claim": {"group_number": r"\bINS ID ", "patient_account_no": r"\bTOT CHG "},
    "invoice": {"vendor_tax_id": r"(?m)^(INVOICE$|Inv No\.|.+ \| Inv No\.)|FAX FROM ",
                "due_date": r"Invoice Date:|\| Date |DATED ",
                "bill_to": r"^Invoice Date:|Qty x Item|INVOICE NO ",
                "tax": r"(?m)^Subtotal:|^Sub |SUBTOTAL "},
}

CLAIM_ROWS = [
    re.compile(r"^\s*\d\s+(?P<dos>\S+ \S+ \S+)\s+\S+ \S+ \S+\s+(?P<pos>\S{2})\s+(?P<code>\S{5})"
               r"(?: (?P<mod>[A-Z0-9]{2}))?\s+(?P<ptr>[A-L]{1,4})\s+(?P<charge>\S+ \S{2})\s+(?P<units>\S+)[ \t]*$", re.M),
    re.compile(r"#\d+ DOS (?P<dos>\S+) \| POS (?P<pos>\S+) \| HCPCS (?P<code>[^\s|-]+)(?:-(?P<mod>[^\s|]+))? \| "
               r"Dx ptr (?P<ptr>\S+) \| Units (?P<units>\S+) \| Charge (?P<charge>\S+)"),
    re.compile(r"^SVC\s+(?P<dos>\S+) (?P<pos>\S+) (?P<code>\S{5})(?: (?P<mod>[A-Z0-9]{2}))? "
               r"(?P<ptr>[A-L]{1,4}) (?P<units>\S+)\s+(?P<charge>\S+)[ \t]*$", re.M),
]
CLAIM_ROW_FIELDS = {"dos": "date_of_service", "pos": "pos", "code": "code", "mod": "modifier",
                    "ptr": "dx_pointer", "units": "units", "charge": "charge"}

INVOICE_ROW_A = re.compile(r"^(?P<desc>.+?)\s{2,}(?P<code>\S{5}|-)\s+(?P<qty>\S+)\s+(?P<unit>\S+)\s+(?P<amount>\S+)[ \t]*$")
INVOICE_ROW_B = re.compile(r"^(?P<qty>[0-9OlISBZ]{1,3}) x (?P<desc>.+?)(?: \((?P<code>[^)]+)\))? @ (?P<unit>\S+) = (?P<amount>\S+)[ \t]*$", re.M)
INVOICE_ROW_C = re.compile(r"^(?P<code>\S{5}|-) (?P<desc>.+?) (?P<qty>\S+) (?P<unit>\S+) (?P<amount>\S+)[ \t]*$")
INVOICE_ROW_FIELDS = {"desc": "description", "code": "code", "qty": "quantity", "unit": "unit_price", "amount": "amount"}


@dataclass
class RulesResult:
    values: dict[str, str | None] = field(default_factory=dict)
    absent: set[str] = field(default_factory=set)
    ambiguous: set[str] = field(default_factory=set)  # matches disagreed; value is the first


def _header(doc_type: str, text: str, out: RulesResult) -> None:
    for path, patterns in HEADER_PATTERNS[doc_type].items():
        readings: list[str | None] = []
        blank = False
        for pattern in patterns:
            for m in re.finditer(pattern, text, re.M):
                groups = m.groupdict()
                raw = f"{groups['last']}, {groups['first']}" if "last" in groups else groups.get("v")
                if raw is None:
                    blank = True
                else:
                    readings.append(normalize(kind_of(doc_type, path), raw))
        if blank and not readings:  # label printed with a blank value
            out.values[path] = None
            out.absent.add(path)
            continue
        if not readings:
            continue
        distinct = list(dict.fromkeys(readings))
        parsed = [r for r in distinct if r is not None]
        out.values[path] = parsed[0] if parsed else None  # None here: matched but unreadable
        if len(distinct) > 1 or blank:
            out.ambiguous.add(path)
    for path, anchor in ABSENT_IF_ANCHOR[doc_type].items():
        if path not in out.values and re.search(anchor, text, re.M):
            out.values[path] = None
            out.absent.add(path)


def _rows(doc_type: str, text: str) -> list[dict[str, str | None]]:
    rows: list[dict] = []
    if doc_type == "claim":
        for rx in CLAIM_ROWS:
            rows += [{CLAIM_ROW_FIELDS[k]: v for k, v in m.groupdict().items()} for m in rx.finditer(text)]
        return rows
    lines = text.split("\n")
    header = next((i for i, ln in enumerate(lines) if re.match(r"^Description\s+HCPCS", ln)), None)
    if header is not None:  # layout A: a table between the header and Subtotal
        for ln in lines[header + 1:]:
            if ln.startswith("Subtotal"):
                break
            if m := INVOICE_ROW_A.match(ln):
                rows.append(m.groupdict())
    rows += [m.groupdict() for m in INVOICE_ROW_B.finditer(text)]
    if text.lstrip().startswith("FAX FROM"):  # layout C: bare rows
        for ln in lines[1:]:
            if re.match(r"(INVOICE NO|SHIP/BILL|SUBTOTAL)", ln):
                continue
            if (m := INVOICE_ROW_C.match(ln)) and (m.group("code") == "-" or normalize("hcpcs", m.group("code"))):
                rows.append(m.groupdict())
    return [{INVOICE_ROW_FIELDS[k]: v for k, v in r.items()} for r in rows]


def extract(doc_type: str, text: str) -> RulesResult:
    out = RulesResult()
    _header(doc_type, text, out)
    for i, row in enumerate(_rows(doc_type, text)):
        for f in LINE[doc_type]:
            path = f"lines[{i}].{f}"
            raw = row.get(f)
            if raw is None or raw == "-":
                out.values[path] = None
                out.absent.add(path)
            else:
                out.values[path] = normalize(kind_of(doc_type, path), raw)
    return out
