"""Seeded synthetic documents: CMS-1500 style claims and DME supplier invoices.

Each document has a truth (canonical field values), a clean page text in one of four layouts, an
OCR text with simulated recognition errors, and a page image of the clean text. Layouts A-C are the
ones the rules were written for; layout D is a narrative layout used only in held-out sets.

All people, plans, providers and suppliers are invented. Codes are real public HCPCS Level II and
ICD-10-CM codes; NPIs have valid check digits but are generated, not looked up.
"""

from __future__ import annotations

import json
import random
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from .normalize import normalize
from .schemas import HEADER, LINE
from .validators import npi_check_digit

FIRST = ["James", "Mary", "Robert", "Patricia", "John", "Jennifer", "Michael", "Linda", "David",
         "Elizabeth", "William", "Barbara", "Carlos", "Susan", "Joseph", "Jessica", "Thomas", "Sarah",
         "Daniel", "Karen", "Wei", "Nancy", "Ahmed", "Lisa", "Kofi", "Betty", "Mateo", "Sandra",
         "Ravi", "Ashley", "Hiroshi", "Dorothy", "Ivan", "Kimberly", "Luis", "Donna"]
LAST = ["Smith", "Johnson", "Williams", "Brown", "Jones", "Garcia", "Miller", "Davis", "Rodriguez",
        "Martinez", "Hernandez", "Lopez", "Gonzalez", "Wilson", "Anderson", "Thomas", "Taylor",
        "Moore", "Jackson", "Martin", "Lee", "Perez", "Thompson", "White", "Harris", "Sanchez",
        "Clark", "Ramirez", "Lewis", "Robinson", "Okafor", "Nguyen", "Patel", "Kowalski", "Sullivan"]
PAYERS = ["Pinecrest Health Plan", "Lakeview Mutual", "Northgate Care"]
PROVIDERS = ["Riverbend Family Medicine", "Summit Sleep Center", "Oak Hollow Orthopedics",
             "Bayside Internal Medicine", "Clearwater Pulmonary Associates", "Maple Grove Clinic",
             "Harborview Endocrine Group", "Ironwood Physical Medicine"]
REFERRERS = ["Dr Alan Pierce", "Dr Grace Ito", "Dr Samuel Odum", "Dr Helen Brandt", "Dr Omar Haddad"]
VENDORS = ["Keystone Medical Supply LLC", "BrightPath DME Inc", "Northshore Respiratory Supply",
           "Allied Home Medical Equipment", "CareWay Mobility Products", "Pioneer Diabetic Supply Co"]
# (code, plain description, low price, high price, modifiers that fit)
HCPCS_ITEMS = [
    ("E0601", "CPAP device", 650, 1400, ["RR", "NU", "KX"]),
    ("A7030", "Full face mask for CPAP", 110, 190, ["NU"]),
    ("A7034", "Nasal interface for CPAP", 80, 140, ["NU"]),
    ("A7037", "CPAP tubing", 25, 60, ["NU"]),
    ("A7038", "Disposable CPAP filter", 3, 9, []),
    ("E0114", "Underarm crutches pair", 40, 90, ["NU", "RR"]),
    ("E0143", "Folding walker with wheels", 70, 160, ["NU", "RR"]),
    ("K0001", "Standard wheelchair", 300, 700, ["RR", "NU"]),
    ("A4253", "Blood glucose test strips box", 25, 70, ["KX"]),
    ("A4259", "Lancets box", 8, 20, []),
    ("E0607", "Home blood glucose monitor", 40, 120, ["NU"]),
    ("L3908", "Wrist hand orthosis", 60, 160, ["RT", "LT"]),
    ("L1820", "Knee orthosis with condylar pads", 120, 300, ["RT", "LT"]),
    ("J1100", "Dexamethasone sodium phosphate injection", 3, 15, []),
    ("J3301", "Triamcinolone acetonide injection", 6, 30, []),
    ("G0008", "Influenza vaccine administration", 20, 45, []),
    ("E0431", "Portable gaseous oxygen system", 90, 260, ["RR", "QF"]),
]
ICD_CODES = ["E11.9", "I10", "G47.33", "M54.50", "J45.909", "E78.5", "M17.11", "S52.501A",
             "Z00.00", "R51.9", "F41.1", "K21.9", "N39.0", "J06.9", "M25.561", "J44.9", "E66.9",
             "M19.031", "S83.241A", "R06.02"]
POS = ["11", "12", "22", "81"]
MONTH_NAMES = ["January", "February", "March", "April", "May", "June", "July", "August",
               "September", "October", "November", "December"]


@dataclass
class Doc:
    doc_id: str
    doc_type: str
    layout: str
    noise: str
    tags: list[str]
    fields: dict[str, str | None]  # canonical truth
    clean_text: str
    text: str = ""  # after OCR noise
    meta: dict = field(default_factory=dict)


# ---------------------------------------------------------------------------------------------
# Truth

def make_npi(rng: random.Random) -> str:
    first9 = str(rng.choice([1, 2])) + "".join(str(rng.randint(0, 9)) for _ in range(8))
    return first9 + npi_check_digit(first9)


def make_ein(rng: random.Random) -> str:
    return f"{rng.randint(10, 98):02d}-{rng.randint(0, 9999999):07d}"


def make_member_id(rng: random.Random, payer: str) -> str:
    if payer == "Pinecrest Health Plan":
        return "PCH" + "".join(str(rng.randint(0, 9)) for _ in range(9))
    if payer == "Lakeview Mutual":
        return "LKV-" + "".join(str(rng.randint(0, 9)) for _ in range(8))
    return f"NG{rng.randint(10, 99)}{rng.choice('ABCDEFHJKMNPRTUVWXY')}{rng.randint(0, 999999):06d}"


def rand_date(rng: random.Random, start: date, end: date) -> date:
    return start + timedelta(days=rng.randint(0, (end - start).days))


def money(d: Decimal) -> str:
    return f"{d:.2f}"


def claim_truth(rng: random.Random) -> tuple[dict, dict]:
    payer = rng.choice(PAYERS)
    first, last = rng.choice(FIRST), rng.choice(LAST)
    sex = rng.choice("MF")
    dob = rand_date(rng, date(1938, 1, 1), date(2004, 12, 31))
    dx = rng.sample(ICD_CODES, rng.randint(1, 4))
    first_dos = rand_date(rng, date(2026, 1, 5), date(2026, 11, 20))
    lines = []
    for _ in range(rng.randint(1, 4)):
        code, _desc, lo, hi, mods = rng.choice(HCPCS_ITEMS)
        units = rng.choice([1, 1, 1, 2, 3]) if lo < 100 else 1
        unit_price = Decimal(rng.randint(lo * 100, hi * 100)) / 100
        ptr = "".join(sorted(rng.sample("ABCD"[:len(dx)], rng.choice([1, 1, min(2, len(dx))]))))
        lines.append({
            "date_of_service": (first_dos + timedelta(days=rng.choice([0, 0, 0, 1, 7]))).isoformat(),
            "pos": rng.choice(POS),
            "code": code,
            "modifier": rng.choice(mods) if mods and rng.random() < 0.6 else None,
            "dx_pointer": ptr,
            "units": str(units),
            "charge": money(unit_price * units),
        })
    total = sum(Decimal(line["charge"]) for line in lines)
    f = {
        "member_id": make_member_id(rng, payer),
        "patient_name": f"{last.upper()}, {first.upper()}",
        "patient_dob": dob.isoformat(),
        "patient_sex": sex,
        "group_number": f"GRP-{rng.randint(1000, 99999)}" if rng.random() < 0.7 else None,
        "patient_account_no": f"ACCT-{rng.randint(10000, 99999)}" if rng.random() < 0.8 else None,
        "diagnosis_codes": ",".join(dx),
        "billing_provider_name": rng.choice(PROVIDERS).upper(),
        "billing_npi": make_npi(rng),
        "tax_id": make_ein(rng),
        "total_charge": money(total),
    }
    for i, line in enumerate(lines):
        for k, v in line.items():
            f[f"lines[{i}].{k}"] = v
    meta = {"payer": payer, "first": first, "last": last, "tags": []}
    if rng.random() < 0.55:
        meta["referring"] = (rng.choice(REFERRERS), make_npi(rng))
        meta["tags"].append("referring_npi_distractor")
    if rng.random() < 0.06:  # the page's total doesn't add up; truth is what's printed
        f["total_charge"] = money(total + Decimal(rng.choice([-10, 10, 100, -1])))
        meta["tags"].append("printed_total_mismatch")
    return f, meta


def invoice_truth(rng: random.Random) -> tuple[dict, dict]:
    vendor = rng.choice(VENDORS)
    inv_date = rand_date(rng, date(2026, 1, 5), date(2026, 11, 20))
    lines = []
    for _ in range(rng.randint(1, 5)):
        code, desc, lo, hi, _mods = rng.choice(HCPCS_ITEMS)
        qty = rng.randint(1, 10) if hi < 100 else rng.randint(1, 2)
        unit = Decimal(rng.randint(lo * 100, hi * 100)) / 100
        lines.append({"description": desc.upper(), "code": code if rng.random() < 0.8 else None,
                      "quantity": str(qty), "unit_price": money(unit), "amount": money(unit * qty)})
    subtotal = sum(Decimal(line["amount"]) for line in lines)
    meta: dict = {"tags": []}
    r = rng.random()
    if r < 0.4:
        tax = (subtotal * Decimal(rng.choice(["0.06", "0.07", "0.0825"]))).quantize(Decimal("0.01"))
        tax_s: str | None = money(tax)
    elif r < 0.7:
        tax, tax_s = Decimal(0), "0.00"
    else:
        tax, tax_s = Decimal(0), None
        meta["tags"].append("no_tax_line")
    total = subtotal + tax
    f = {
        "vendor_name": vendor.upper(),
        "vendor_tax_id": make_ein(rng) if rng.random() < 0.85 else None,
        "invoice_number": f"INV-{rng.randint(10000, 999999)}",
        "invoice_date": inv_date.isoformat(),
        "due_date": (inv_date + timedelta(days=rng.choice([15, 30, 30, 45]))).isoformat() if rng.random() < 0.8 else None,
        "bill_to": f"{rng.choice(PAYERS)} Claims Dept".upper() if rng.random() < 0.9 else None,
        "subtotal": money(subtotal),
        "tax": tax_s,
        "total": money(total),
    }
    for i, line in enumerate(lines):
        for k, v in line.items():
            f[f"lines[{i}].{k}"] = v
    if rng.random() < 0.06:
        f["total"] = money(total + Decimal(rng.choice([10, -10, 1])))
        meta["tags"].append("printed_total_mismatch")
    return f, meta


# ---------------------------------------------------------------------------------------------
# Rendering

def d(iso: str) -> date:
    return date.fromisoformat(iso)


def fmt_date(iso: str, style: str) -> str:
    x = d(iso)
    return {
        "mm dd yyyy": f"{x.month:02d} {x.day:02d} {x.year}",
        "mm dd yy": f"{x.month:02d} {x.day:02d} {x.year % 100:02d}",
        "iso": x.isoformat(),
        "mm/dd/yyyy": f"{x.month:02d}/{x.day:02d}/{x.year}",
        "mm/dd/yy": f"{x.month:02d}/{x.day:02d}/{x.year % 100:02d}",
        "mm-dd-yyyy": f"{x.month:02d}-{x.day:02d}-{x.year}",
        "long": f"{MONTH_NAMES[x.month - 1]} {x.day}, {x.year}",
    }[style]


def fmt_money(v: str, style: str) -> str:
    amount = Decimal(v)
    return {
        "boxes": f"{int(amount)} {v[-2:]}",
        "dollar": f"${amount:,.2f}",
        "plain": f"{amount:.2f}",
        "usd": f"USD {amount:,.2f}",
    }[style]


def lines_of(f: dict, doc_type: str) -> list[dict]:
    out = []
    i = 0
    while f"lines[{i}].{next(iter(LINE[doc_type]))}" in f:
        out.append({k: f.get(f"lines[{i}].{k}") for k in LINE[doc_type]})
        i += 1
    return out


def render_claim(f: dict, meta: dict, layout: str) -> str:
    last, first = meta["last"].upper(), meta["first"].upper()
    dx = f["diagnosis_codes"].split(",")
    lines = lines_of(f, "claim")
    ref = meta.get("referring")
    sex_word = {"M": "Male", "F": "Female"}[f["patient_sex"]]
    out: list[str] = []
    if layout == "A":  # CMS-1500 box layout
        out += ["HEALTH INSURANCE CLAIM FORM",
                "APPROVED BY NATIONAL UNIFORM CLAIM COMMITTEE (NUCC) 02/12",
                meta["payer"].upper(),
                f"1a. INSURED'S I.D. NUMBER          {f['member_id']}",
                f"2. PATIENT'S NAME (Last Name, First Name)     {last}, {first}",
                f"3. PATIENT'S BIRTH DATE   {fmt_date(f['patient_dob'], 'mm dd yyyy')}    SEX  {f['patient_sex']}",
                f"11. INSURED'S POLICY GROUP OR FECA NUMBER   {f['group_number'] or ''}".rstrip()]
        if ref:
            out.append(f"17. NAME OF REFERRING PROVIDER   {ref[0].upper()}    17b. NPI {ref[1]}")
        out += ["21. DIAGNOSIS OR NATURE OF ILLNESS OR INJURY   ICD Ind. 0",
                "    " + "   ".join(f"{'ABCD'[i]}. {c}" for i, c in enumerate(dx)),
                "24. A. DATE(S) OF SERVICE   B. PLACE OF SERVICE   D. PROCEDURES, SERVICES, OR SUPPLIES   "
                "E. DIAGNOSIS POINTER   F. $ CHARGES   G. DAYS OR UNITS"]
        for i, ln in enumerate(lines, 1):
            dos = fmt_date(ln["date_of_service"], "mm dd yy")
            out.append(f"{i}  {dos}  {dos}  {ln['pos']}  {ln['code']} {ln['modifier'] or '  '}  "
                       f"{ln['dx_pointer']}  {fmt_money(ln['charge'], 'boxes')}  {ln['units']}")
        out += [f"25. FEDERAL TAX I.D. NUMBER   {f['tax_id']}   EIN",
                f"26. PATIENT'S ACCOUNT NO.   {f['patient_account_no'] or ''}".rstrip(),
                f"28. TOTAL CHARGE   $ {fmt_money(f['total_charge'], 'boxes')}",
                "33. BILLING PROVIDER INFO & PH #   " + f["billing_provider_name"],
                f"    a. {f['billing_npi']}"]
    elif layout == "B":  # payer portal export
        out += [f"CLAIM SUBMISSION SUMMARY - {meta['payer']}",
                f"Member ID: {f['member_id']}",
                f"Patient: {meta['first']} {meta['last']}",
                f"DOB: {fmt_date(f['patient_dob'], 'iso')}    Sex: {sex_word}",
                f"Group #: {f['group_number'] or ''}".rstrip(),
                f"Account: {f['patient_account_no'] or ''}".rstrip(),
                "Diagnoses: " + "; ".join(dx),
                "Service lines:"]
        for i, ln in enumerate(lines, 1):
            mod = f"-{ln['modifier']}" if ln["modifier"] else ""
            out.append(f" #{i} DOS {fmt_date(ln['date_of_service'], 'mm/dd/yyyy')} | POS {ln['pos']} | "
                       f"HCPCS {ln['code']}{mod} | Dx ptr {ln['dx_pointer']} | Units {ln['units']} | "
                       f"Charge {fmt_money(ln['charge'], 'dollar')}")
        out += [f"Total billed: {fmt_money(f['total_charge'], 'dollar')}",
                f"Billing provider: {f['billing_provider_name'].title()}",
                f"Billing NPI: {f['billing_npi']}"]
        if ref:
            out.append(f"Referring NPI: {ref[1]}")
        out.append(f"TIN: {f['tax_id']}")
    elif layout == "C":  # terse fax cover sheet
        grp = f"      GRP {f['group_number']}" if f["group_number"] else ""
        out += [f"*** FAX *** PAGE 1/1   {meta['payer'].upper()}",
                f"INS ID {f['member_id']}        PT NAME (L F) {last} {first}",
                f"DOB {fmt_date(f['patient_dob'], 'mm/dd/yy')}  SX {f['patient_sex']}{grp}"]
        if ref:
            out.append(f"REF PROV NPI {ref[1]}")
        out.append("DX: " + " ".join(dx))
        for ln in lines:
            mod = f" {ln['modifier']}" if ln["modifier"] else ""
            out.append(f"SVC  {fmt_date(ln['date_of_service'], 'mm/dd/yy')} {ln['pos']} {ln['code']}{mod} "
                       f"{ln['dx_pointer']} {ln['units']}  {fmt_money(ln['charge'], 'plain')}")
        acct = f"   ACCT {f['patient_account_no']}" if f["patient_account_no"] else ""
        out += [f"TOT CHG {fmt_money(f['total_charge'], 'plain')}{acct}",
                f"BILL PROV {f['billing_provider_name']} NPI {f['billing_npi']} TAX ID {f['tax_id']}"]
    else:  # D: narrative statement, held-out only
        sex_word = sex_word.lower()
        out.append(f"Statement of services for {meta['first']} {meta['last']} (member {f['member_id']}, "
                   f"born {fmt_date(f['patient_dob'], 'long')}, {sex_word}).")
        extras = []
        if f["group_number"]:
            extras.append(f"Plan group {f['group_number']}")
        if f["patient_account_no"]:
            extras.append(f"Our account reference {f['patient_account_no']}")
        if extras:
            out.append("; ".join(extras) + ".")
        if ref:
            out.append(f"Ordered by {ref[0]}, NPI {ref[1]}.")
        out.append("Conditions treated: " + ", ".join(dx) + ".")
        for ln in lines:
            mod = f" (modifier {ln['modifier']})" if ln["modifier"] else ""
            out.append(f"On {fmt_date(ln['date_of_service'], 'long')} at place of service {ln['pos']} we supplied "
                       f"{ln['code']}{mod} x{ln['units']} for diagnosis {ln['dx_pointer']}: "
                       f"{fmt_money(ln['charge'], 'usd')}.")
        out += [f"Amount billed in total: {fmt_money(f['total_charge'], 'usd')}.",
                f"Submitted by {f['billing_provider_name'].title()}, National Provider Identifier "
                f"{f['billing_npi']}, employer ID {f['tax_id']}."]
    return "\n".join(out) + "\n"


def render_invoice(f: dict, meta: dict, layout: str) -> str:
    lines = lines_of(f, "invoice")
    vendor = f["vendor_name"].title().replace("Llc", "LLC").replace("Dme", "DME")
    out: list[str] = []
    if layout == "A":
        out.append(vendor)
        if f["vendor_tax_id"]:
            out.append(f"Tax ID: {f['vendor_tax_id']}")
        out += ["INVOICE", f"Invoice #: {f['invoice_number']}",
                f"Invoice Date: {fmt_date(f['invoice_date'], 'long')}"]
        if f["due_date"]:
            out.append(f"Due Date: {fmt_date(f['due_date'], 'long')}")
        if f["bill_to"]:
            out.append(f"Bill To: {f['bill_to'].title()}")
        out.append(f"{'Description':<44}HCPCS   Qty   Unit Price   Amount")
        for ln in lines:
            out.append(f"{ln['description'].title():<44}{ln['code'] or '-':<8}{ln['quantity']:<6}"
                       f"{fmt_money(ln['unit_price'], 'plain'):<13}{fmt_money(ln['amount'], 'plain')}")
        out.append(f"Subtotal: {fmt_money(f['subtotal'], 'plain')}")
        if f["tax"] is not None:
            out.append(f"Tax: {fmt_money(f['tax'], 'plain')}")
        out.append(f"Total Due: {fmt_money(f['total'], 'dollar')}")
    elif layout == "B":
        head = [vendor]
        if f["vendor_tax_id"]:
            head.append(f"EIN {f['vendor_tax_id']}")
        head += [f"Inv No. {f['invoice_number']}", f"Date {fmt_date(f['invoice_date'], 'mm/dd/yy')}"]
        if f["due_date"]:
            head.append(f"Due {fmt_date(f['due_date'], 'mm/dd/yy')}")
        out.append(" | ".join(head))
        if f["bill_to"]:
            out.append(f"Customer: {f['bill_to'].title()}")
        out.append("Qty x Item @ Price = Line")
        for ln in lines:
            code = f" ({ln['code']})" if ln["code"] else ""
            out.append(f"{ln['quantity']} x {ln['description'].lower()}{code} @ "
                       f"{fmt_money(ln['unit_price'], 'plain')} = {fmt_money(ln['amount'], 'plain')}")
        tail = [f"Sub {fmt_money(f['subtotal'], 'plain')}"]
        if f["tax"] is not None:
            tail.append(f"Tax {fmt_money(f['tax'], 'plain')}")
        tail.append(f"TOTAL {fmt_money(f['total'], 'dollar')}")
        out.append("  ".join(tail))
    elif layout == "C":
        fed = f"  FED ID {f['vendor_tax_id']}" if f["vendor_tax_id"] else ""
        out.append(f"FAX FROM {f['vendor_name']}{fed}")
        due = f"  PAY BY {fmt_date(f['due_date'], 'mm-dd-yyyy')}" if f["due_date"] else ""
        out.append(f"INVOICE NO {f['invoice_number']}  DATED {fmt_date(f['invoice_date'], 'mm-dd-yyyy')}{due}")
        if f["bill_to"]:
            out.append(f"SHIP/BILL {f['bill_to']}")
        for ln in lines:
            out.append(f"{ln['code'] or '-'} {ln['description']} {ln['quantity']} "
                       f"{fmt_money(ln['unit_price'], 'plain')} {fmt_money(ln['amount'], 'plain')}")
        tax = f" SALES TAX {fmt_money(f['tax'], 'plain')}" if f["tax"] is not None else ""
        out.append(f"SUBTOTAL {fmt_money(f['subtotal'], 'plain')}{tax} BALANCE DUE {fmt_money(f['total'], 'plain')}")
    else:  # D, held-out only
        tid = f", taxpayer no. {f['vendor_tax_id']}" if f["vendor_tax_id"] else ""
        out.append(f"Billing statement from {vendor}{tid}.")
        parts = [f"Reference {f['invoice_number']}", f"issued {fmt_date(f['invoice_date'], 'iso')}"]
        if f["due_date"]:
            parts.append(f"payable by {fmt_date(f['due_date'], 'iso')}")
        if f["bill_to"]:
            parts.append(f"addressed to {f['bill_to'].title()}")
        out.append(", ".join(parts) + ".")
        for ln in lines:
            code = f" [{ln['code']}]" if ln["code"] else ""
            out.append(f"- {ln['description'].capitalize()}{code}: {ln['quantity']} at "
                       f"{fmt_money(ln['unit_price'], 'usd')} each, {fmt_money(ln['amount'], 'usd')}")
        tax = f"; tax {fmt_money(f['tax'], 'usd')}" if f["tax"] is not None else ""
        out.append(f"Before tax {fmt_money(f['subtotal'], 'usd')}{tax}; please remit {fmt_money(f['total'], 'usd')}.")
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------------------------------------
# OCR noise

CONFUSE = {"0": "O", "O": "0", "1": "l", "l": "1", "I": "1", "5": "S", "S": "5", "8": "B",
           "B": "8", "2": "Z", "6": "G", ".": ",", ",": "."}
NOISE = {"clean": (0.0, 0.0, 0.0), "light": (0.015, 0.003, 0.0), "heavy": (0.045, 0.01, 0.15)}


def ocr_noise(text: str, level: str, rng: random.Random) -> str:
    """Character swaps, drops and merged lines at the given level's rates."""
    p_sub, p_drop, p_merge = NOISE[level]
    if level == "clean":
        return text
    chars = []
    for ch in text:
        r = rng.random()
        if ch in CONFUSE and r < p_sub:
            chars.append(CONFUSE[ch])
        elif ch.strip() and r > 1 - p_drop:
            continue
        else:
            chars.append(ch)
    lines = "".join(chars).split("\n")
    merged: list[str] = []
    for line in lines:
        if merged and line and rng.random() < p_merge:
            merged[-1] = merged[-1] + "  " + line.strip()
        else:
            merged.append(line)
    return "\n".join(merged)


def render_png(text: str, path: Path, rng: random.Random, noise: str) -> None:
    from PIL import Image, ImageDraw, ImageFilter, ImageFont

    lines = text.rstrip("\n").split("\n")
    font = ImageFont.load_default(size=15)
    width = max(900, 20 + max(int(font.getlength(line)) for line in lines))
    img = Image.new("L", (width, 40 + 22 * len(lines)), 255)
    draw = ImageDraw.Draw(img)
    for i, line in enumerate(lines):
        draw.text((14, 18 + 22 * i), line, fill=rng.randint(10, 60), font=font)
    if noise != "clean":
        for _ in range(int(img.width * img.height * (0.0008 if noise == "light" else 0.003))):
            draw.point((rng.randrange(img.width), rng.randrange(img.height)), fill=rng.randint(0, 120))
        img = img.rotate(rng.uniform(-1.2, 1.2), fillcolor=255, expand=False)
        if noise == "heavy":
            img = img.filter(ImageFilter.GaussianBlur(0.6))
    img.save(path, optimize=True)


# ---------------------------------------------------------------------------------------------

def generate(n: int, seed: int, layouts: str = "ABC", unseen_share: float = 0.0) -> list[Doc]:
    """n documents. With unseen_share > 0, that share uses layout D (not in `layouts`)."""
    rng = random.Random(seed)
    docs = []
    for i in range(n):
        doc_type = "claim" if rng.random() < 0.55 else "invoice"
        layout = "D" if rng.random() < unseen_share else rng.choice(layouts)
        noise = rng.choices(["clean", "light", "heavy"], weights=[4, 4, 2])[0]
        f, meta = claim_truth(rng) if doc_type == "claim" else invoice_truth(rng)
        # canonical truth must survive its own normalizer
        for path, value in f.items():
            kind = (LINE[doc_type][path.split(".", 1)[1]] if path.startswith("lines[")
                    else HEADER[doc_type][path])
            assert value is None or normalize(kind, value) == value, (path, value)
        clean = render_claim(f, meta, layout) if doc_type == "claim" else render_invoice(f, meta, layout)
        doc = Doc(doc_id=f"s{seed}-{i:03d}", doc_type=doc_type, layout=layout, noise=noise,
                  tags=meta["tags"] + ([f"unseen_layout"] if layout == "D" else []),
                  fields=f, clean_text=clean)
        doc.text = ocr_noise(clean, noise, rng)
        docs.append(doc)
    return docs


def write_set(docs: list[Doc], out_dir: Path, seed: int, images: bool = True) -> None:
    (out_dir / "docs").mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed + 1)
    with open(out_dir / "labels.jsonl", "w", encoding="utf-8") as fh:
        for doc in docs:
            (out_dir / "docs" / f"{doc.doc_id}.txt").write_text(doc.text, encoding="utf-8")
            if images:
                render_png(doc.clean_text, out_dir / "docs" / f"{doc.doc_id}.png", rng, doc.noise)
            row = asdict(doc)
            row.pop("text")
            row.pop("meta")
            fh.write(json.dumps(row) + "\n")
