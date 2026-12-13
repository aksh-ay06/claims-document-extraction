"""Turn raw readings (from regexes, models or reviewers) into one canonical string per field kind.

Every tier goes through the same normalizers, so "03 14 2026", "2026-03-14" and "March 14, 2026"
compare equal, and scoring compares canonical strings. A normalizer returns None when the reading
can't be parsed as its kind.
"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

MONTHS = {name: i for i, name in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august", "september",
     "october", "november", "december"], start=1)}
MONTH_ABBR = {name[:3]: i for name, i in MONTHS.items()}

# OCR swaps inside a token that must be numeric.
DIGIT_FIX = str.maketrans({"O": "0", "o": "0", "D": "0", "Q": "0", "l": "1", "I": "1", "i": "1",
                           "|": "1", "!": "1", "S": "5", "s": "5", "B": "8", "Z": "2", "z": "2",
                           "G": "6"})
# OCR swaps inside a token that must be letters.
LETTER_FIX = str.maketrans({"0": "O", "1": "I", "5": "S", "8": "B", "2": "Z", "6": "G"})


def fix_digits(s: str) -> str:
    return s.translate(DIGIT_FIX)


def _collapse(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def two_digit_year(yy: int) -> int:
    """Pivot for two-digit years: 00-30 -> 2000s, 31-99 -> 1900s (birth dates)."""
    return 2000 + yy if yy <= 30 else 1900 + yy


def norm_date(raw: str) -> str | None:
    s = _collapse(raw).strip(".,;:")
    m = re.fullmatch(r"([A-Za-z]{3,9})\.?\s+(\S{1,2}?),?\s+(\S{4})", s)
    if m:
        month = MONTHS.get(m.group(1).lower()) or MONTH_ABBR.get(m.group(1).lower()[:3])
        if not month:
            return None
        return _iso(fix_digits(m.group(3)), month, fix_digits(m.group(2)))
    s = fix_digits(s)
    if m := re.fullmatch(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", s):
        return _iso(m.group(1), m.group(2), m.group(3))
    if m := re.fullmatch(r"(\d{1,2})[-/. ](\d{1,2})[-/. ](\d{4}|\d{2})", s):
        return _iso(m.group(3), m.group(1), m.group(2))
    if m := re.fullmatch(r"(\d{2})(\d{2})(\d{4})", s):
        return _iso(m.group(3), m.group(1), m.group(2))
    return None


def _iso(y, m, d) -> str | None:
    try:
        y, m, d = int(y), int(m), int(d)
        if y < 100:
            y = two_digit_year(y)
        out = date(y, m, d)
    except (ValueError, TypeError):
        return None
    if not 1900 <= out.year <= 2035:
        return None
    return out.isoformat()


def norm_money(raw: str) -> str | None:
    s = raw.strip().replace("USD", "").replace("$", "").strip()
    s = fix_digits(s)
    if m := re.fullmatch(r"(\d+) (\d{2})", s):  # CMS-1500 box 24F/28: dollars and cents in separate cells
        s = f"{m.group(1)}.{m.group(2)}"
    s = s.replace(" ", "")
    if re.fullmatch(r"\d{1,3}(,\d{3})*(\.\d{1,2})?|\d+(\.\d{1,2})?", s):
        s = s.replace(",", "")
    elif re.fullmatch(r"[\d,]*,\d{2}", s):  # OCR read the decimal point as a comma
        s = s[:-3].replace(",", "") + "." + s[-2:]
    else:
        return None
    try:
        value = Decimal(s).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except InvalidOperation:
        return None
    return f"{value:.2f}"


def norm_int(raw: str) -> str | None:
    s = fix_digits(raw.strip())
    return str(int(s)) if re.fullmatch(r"\d{1,4}", s) else None


def norm_npi(raw: str) -> str | None:
    s = re.sub(r"[\s-]", "", fix_digits(raw))
    return s if re.fullmatch(r"\d{10}", s) else None


def norm_ein(raw: str) -> str | None:
    s = re.sub(r"[\s-]", "", fix_digits(raw))
    return f"{s[:2]}-{s[2:]}" if re.fullmatch(r"\d{9}", s) else None


ICD_RE = re.compile(r"[A-TV-Z][0-9][0-9A-Z](\.[0-9A-Z]{1,4})?")


def norm_icd_code(token: str) -> str | None:
    t = token.strip().upper().replace(".", "")
    if len(t) < 3:
        return None
    t = t[0].translate(LETTER_FIX) + fix_digits(t[1]) + t[2:]
    code = t[:3] + ("." + t[3:] if len(t) > 3 else "")
    return code if ICD_RE.fullmatch(code) else None


def norm_icd_list(raw: str | list) -> str | None:
    if isinstance(raw, list):
        raw = ",".join(str(x) for x in raw if x)
    s = re.sub(r"(?<![A-Z0-9])[A-L][.)]\s", " ", raw.upper())  # box 21 markers "A. " "B) "
    codes = [c for c in (norm_icd_code(t) for t in re.split(r"[,;\s]+", s) if t) if c]
    return ",".join(codes) if codes else None


def norm_hcpcs(raw: str) -> str | None:
    s = raw.strip().upper()
    if len(s) != 5:
        return None
    s = s[0].translate(LETTER_FIX) + fix_digits(s[1:])
    return s if re.fullmatch(r"[A-V]\d{4}", s) else None


def norm_modifier(raw: str) -> str | None:
    s = raw.strip().upper()
    return s if re.fullmatch(r"[A-Z0-9]{2}", s) else None


def norm_pos(raw: str) -> str | None:
    s = fix_digits(raw.strip())
    return s.zfill(2) if re.fullmatch(r"\d{1,2}", s) and s != "0" else None


def norm_pointer(raw: str) -> str | None:
    s = re.sub(r"[\s,]", "", raw.upper())
    return s if re.fullmatch(r"[A-L]{1,4}", s) else None


def norm_name(raw: str) -> str | None:
    s = _collapse(raw.upper().translate(LETTER_FIX))
    s = re.sub(r"[^A-Z ,'-]", "", s).strip(" ,")
    if "," in s:
        last, first = (part.strip() for part in s.split(",", 1))
    else:
        tokens = s.split()
        if len(tokens) < 2:
            return None
        last, first = tokens[-1], " ".join(tokens[:-1])
    if not last or not first:
        return None
    return f"{last}, {first}"


def norm_text(raw: str) -> str | None:
    s = _collapse(raw.upper()).strip(" .,;:")
    return s or None


def norm_text_id(raw: str) -> str | None:
    """Reference numbers like INV-485045 or ACCT-60530: a letter prefix, then a run of digits.
    Fixes OCR swaps only where the shape is unambiguous: a prefix of letters with at most one
    digit-for-letter swap, and a numeric part of four or more characters with at most one
    letter-for-digit swap (two when it has five or more). Anything else is left as printed."""
    s = re.sub(r"\s", "", raw.upper())
    m = re.fullmatch(r"([A-Z0-9]{2,5})-([A-Z0-9]{4,})", s)
    if not m:
        return s or None
    prefix, num = m.groups()
    if sum(c.isdigit() for c in prefix) == 1 and prefix.translate(LETTER_FIX).isalpha():
        prefix = prefix.translate(LETTER_FIX)
    if 0 < sum(not c.isdigit() for c in num) <= (2 if len(num) >= 5 else 1) and fix_digits(num).isdigit():
        num = fix_digits(num)
    return f"{prefix}-{num}"


def norm_member_id(raw: str) -> str | None:
    s = re.sub(r"\s", "", raw.upper())
    m = re.fullmatch(r"([A-Z]{2,3}-?)([A-Z0-9]+)", s)
    if not m:
        return s or None
    prefix, rest = m.groups()
    # Plan formats are letters then digits, except Northgate's fifth character (NG12A345678).
    if prefix.startswith("NG") and len(rest) == 9:
        rest = fix_digits(rest[:2]) + rest[2].translate(LETTER_FIX) + fix_digits(rest[3:])
    else:
        rest = fix_digits(rest)
    return prefix + rest


def norm_sex(raw: str) -> str | None:
    s = raw.strip().upper()
    return {"M": "M", "MALE": "M", "F": "F", "FEMALE": "F", "U": "U"}.get(s)


NORMALIZERS = {
    "date": norm_date,
    "money": norm_money,
    "int": norm_int,
    "npi": norm_npi,
    "ein": norm_ein,
    "icd_list": norm_icd_list,
    "hcpcs": norm_hcpcs,
    "modifier": norm_modifier,
    "pos": norm_pos,
    "pointer": norm_pointer,
    "name": norm_name,
    "org": norm_text,
    "text": norm_text,
    "text_id": norm_text_id,
    "member_id": norm_member_id,
    "sex": norm_sex,
}


def normalize(kind: str, raw) -> str | None:
    if raw is None:
        return None
    if isinstance(raw, (int, float, Decimal)):
        raw = str(raw)
    if isinstance(raw, str) and not raw.strip():
        return None
    if isinstance(raw, str) and raw.strip().lower() in {"null", "none", "n/a"}:
        return None
    try:
        return NORMALIZERS[kind](raw)
    except (ValueError, TypeError, IndexError):
        return None
