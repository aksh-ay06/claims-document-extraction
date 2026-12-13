"""Field registry, the validated output schemas, and the schemas the models answer in.

Internally a document is a flat dict of canonical strings keyed by path: "member_id",
"lines[0].charge". The typed Pydantic models (Claim, Invoice) are what a downstream claims system
would receive; `to_model` is the schema-validity check.
"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, ValidationError, field_validator

from .normalize import ICD_RE

DocType = Literal["claim", "invoice"]
DOC_TYPES: tuple[str, ...] = ("claim", "invoice")

# path -> kind (the normalizer and validator to use)
HEADER: dict[str, dict[str, str]] = {
    "claim": {
        "member_id": "member_id",
        "patient_name": "name",
        "patient_dob": "date",
        "patient_sex": "sex",
        "group_number": "text_id",
        "patient_account_no": "text_id",
        "diagnosis_codes": "icd_list",
        "billing_provider_name": "org",
        "billing_npi": "npi",
        "tax_id": "ein",
        "total_charge": "money",
    },
    "invoice": {
        "vendor_name": "org",
        "vendor_tax_id": "ein",
        "invoice_number": "text_id",
        "invoice_date": "date",
        "due_date": "date",
        "bill_to": "org",
        "subtotal": "money",
        "tax": "money",
        "total": "money",
    },
}
LINE: dict[str, dict[str, str]] = {
    "claim": {
        "date_of_service": "date",
        "pos": "pos",
        "code": "hcpcs",
        "modifier": "modifier",
        "dx_pointer": "pointer",
        "units": "int",
        "charge": "money",
    },
    "invoice": {
        "description": "text",
        "code": "hcpcs",
        "quantity": "int",
        "unit_price": "money",
        "amount": "money",
    },
}
OPTIONAL_HEADER = {
    "claim": {"group_number", "patient_account_no"},
    "invoice": {"vendor_tax_id", "due_date", "bill_to", "tax"},
}
OPTIONAL_LINE = {"claim": {"modifier"}, "invoice": {"code"}}

FIELD_HELP: dict[str, dict[str, str]] = {
    "claim": {
        "member_id": "insured's / member ID (CMS-1500 box 1a)",
        "patient_name": "patient's name, as LAST, FIRST (box 2)",
        "patient_dob": "patient's date of birth (box 3), not a date of service",
        "patient_sex": "patient's sex, M or F (box 3)",
        "group_number": "insured's policy group number (box 11); null if blank",
        "patient_account_no": "patient's account number at the provider (box 26); null if blank",
        "diagnosis_codes": "ICD-10-CM codes in box 21 order, comma separated",
        "billing_provider_name": "billing provider organization name (box 33)",
        "billing_npi": "billing provider's NPI (box 33a). Not the referring provider's NPI (box 17b)",
        "tax_id": "billing provider's federal tax ID / EIN (box 25), NN-NNNNNNN",
        "total_charge": "total charge as printed (box 28)",
        "date_of_service": "service line date of service (box 24A)",
        "pos": "service line place of service, two digits (box 24B)",
        "code": "service line HCPCS code, five characters (box 24D)",
        "modifier": "service line modifier (box 24D); null if none",
        "dx_pointer": "service line diagnosis pointer letters, e.g. A or AB (box 24E)",
        "units": "service line days or units (box 24G)",
        "charge": "service line charge (box 24F)",
    },
    "invoice": {
        "vendor_name": "the supplier issuing the invoice",
        "vendor_tax_id": "the supplier's EIN / tax ID; null if not printed",
        "invoice_number": "invoice number as printed",
        "invoice_date": "date the invoice was issued",
        "due_date": "payment due date; null if not printed",
        "bill_to": "who the invoice is addressed to; null if not printed",
        "subtotal": "subtotal before tax",
        "tax": "tax amount; null if no tax line is printed",
        "total": "total due as printed",
        "description": "line item description",
        "code": "line item HCPCS code; null if none",
        "quantity": "line item quantity",
        "unit_price": "line item unit price",
        "amount": "line item amount",
    },
}

LINE_PATH = re.compile(r"lines\[(\d+)\]\.(\w+)$")


def kind_of(doc_type: str, path: str) -> str:
    if m := LINE_PATH.match(path):
        return LINE[doc_type][m.group(2)]
    return HEADER[doc_type][path]


def field_name(path: str) -> str:
    """'lines[2].charge' -> 'charge'; header paths unchanged."""
    m = LINE_PATH.match(path)
    return m.group(2) if m else path


def field_key(path: str) -> str:
    """Group line fields across lines for reporting: 'lines[2].charge' -> 'lines[].charge'."""
    m = LINE_PATH.match(path)
    return f"lines[].{m.group(2)}" if m else path


def is_optional(doc_type: str, path: str) -> bool:
    if m := LINE_PATH.match(path):
        return m.group(2) in OPTIONAL_LINE[doc_type]
    return path in OPTIONAL_HEADER[doc_type]


def line_indexes(values: dict) -> list[int]:
    return sorted({int(m.group(1)) for p in values if (m := LINE_PATH.match(p))})


def expected_paths(doc_type: str, *sources: dict) -> list[str]:
    """Every header path, plus every line path for each line index any source has."""
    n = max((max(line_indexes(s), default=-1) + 1 for s in sources), default=0)
    paths = list(HEADER[doc_type])
    for i in range(n):
        paths += [f"lines[{i}].{f}" for f in LINE[doc_type]]
    return paths


def help_for(doc_type: str, path: str) -> str:
    return FIELD_HELP[doc_type][field_name(path)]


# ---------------------------------------------------------------------------------------------
# Validated output: what the claims system receives.

HCPCS = r"^[A-V]\d{4}$"


class ClaimLine(BaseModel):
    date_of_service: date
    pos: str = Field(pattern=r"^\d{2}$")
    code: str = Field(pattern=HCPCS)
    modifier: str | None = Field(default=None, pattern=r"^[A-Z0-9]{2}$")
    dx_pointer: str = Field(pattern=r"^[A-L]{1,4}$")
    units: int = Field(gt=0)
    charge: Decimal = Field(ge=0)


class Claim(BaseModel):
    member_id: str
    patient_name: str = Field(pattern=r"^[A-Z' -]+, [A-Z' -]+$")
    patient_dob: date
    patient_sex: Literal["M", "F", "U"]
    group_number: str | None = None
    patient_account_no: str | None = None
    diagnosis_codes: list[str] = Field(min_length=1, max_length=12)
    billing_provider_name: str
    billing_npi: str = Field(pattern=r"^\d{10}$")
    tax_id: str = Field(pattern=r"^\d{2}-\d{7}$")
    total_charge: Decimal = Field(ge=0)
    lines: list[ClaimLine] = Field(min_length=1)

    @field_validator("diagnosis_codes", mode="before")
    @classmethod
    def split_codes(cls, v):
        return v.split(",") if isinstance(v, str) else v

    @field_validator("diagnosis_codes")
    @classmethod
    def icd_shape(cls, v):
        bad = [c for c in v if not ICD_RE.fullmatch(c)]
        if bad:
            raise ValueError(f"not ICD-10-CM codes: {bad}")
        return v


class InvoiceLine(BaseModel):
    description: str
    code: str | None = Field(default=None, pattern=HCPCS)
    quantity: int = Field(gt=0)
    unit_price: Decimal = Field(ge=0)
    amount: Decimal = Field(ge=0)


class Invoice(BaseModel):
    vendor_name: str
    vendor_tax_id: str | None = Field(default=None, pattern=r"^\d{2}-\d{7}$")
    invoice_number: str
    invoice_date: date
    due_date: date | None = None
    bill_to: str | None = None
    subtotal: Decimal = Field(ge=0)
    tax: Decimal | None = Field(default=None, ge=0)
    total: Decimal = Field(ge=0)
    lines: list[InvoiceLine] = Field(min_length=1)


MODELS = {"claim": Claim, "invoice": Invoice}


def unflatten(doc_type: str, flat: dict) -> dict:
    out: dict = {k: flat.get(k) for k in HEADER[doc_type]}
    lines: dict[int, dict] = {}
    for p, v in flat.items():
        if m := LINE_PATH.match(p):
            lines.setdefault(int(m.group(1)), {})[m.group(2)] = v
    out["lines"] = [lines[i] for i in sorted(lines) if any(x is not None for x in lines[i].values())]
    return out


def to_model(doc_type: str, flat: dict) -> tuple[BaseModel | None, str | None]:
    """Validate a flat result against the output schema. Returns (model, None) or (None, error)."""
    try:
        return MODELS[doc_type].model_validate(unflatten(doc_type, flat)), None
    except ValidationError as e:
        return None, "; ".join(f"{'.'.join(map(str, err['loc']))}: {err['msg']}" for err in e.errors()[:5])


# ---------------------------------------------------------------------------------------------
# What the models answer in (structured outputs). Values are raw strings: the same normalizers
# then run on model output, rule output and reviewer input.

class ClaimLineOut(BaseModel):
    date_of_service: str | None
    pos: str | None
    code: str | None
    modifier: str | None
    dx_pointer: str | None
    units: str | None
    charge: str | None


class ClaimOut(BaseModel):
    member_id: str | None
    patient_name: str | None
    patient_dob: str | None
    patient_sex: str | None
    group_number: str | None
    patient_account_no: str | None
    diagnosis_codes: list[str]
    billing_provider_name: str | None
    billing_npi: str | None
    tax_id: str | None
    total_charge: str | None
    lines: list[ClaimLineOut]


class InvoiceLineOut(BaseModel):
    description: str | None
    code: str | None
    quantity: str | None
    unit_price: str | None
    amount: str | None


class InvoiceOut(BaseModel):
    vendor_name: str | None
    vendor_tax_id: str | None
    invoice_number: str | None
    invoice_date: str | None
    due_date: str | None
    bill_to: str | None
    subtotal: str | None
    tax: str | None
    total: str | None
    lines: list[InvoiceLineOut]


OUTPUT_MODELS = {"claim": ClaimOut, "invoice": InvoiceOut}


class ResolvedField(BaseModel):
    path: str = Field(description="the field path exactly as given, e.g. lines[1].charge")
    value: str | None = Field(description="the value as printed, in the requested format; null if not on the page")
    evidence: str | None = Field(description="the shortest span of document text that shows the value")


class ResolveOut(BaseModel):
    fields: list[ResolvedField]


def output_to_raw(doc_type: str, data: dict) -> dict[str, object]:
    """A model's structured answer -> flat raw readings (not yet normalized)."""
    flat: dict[str, object] = {k: data.get(k) for k in HEADER[doc_type]}
    for i, line in enumerate(data.get("lines") or []):
        for f in LINE[doc_type]:
            flat[f"lines[{i}].{f}"] = (line or {}).get(f)
    return flat
