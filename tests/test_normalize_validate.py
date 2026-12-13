import pytest

from claims_extract.normalize import normalize
from claims_extract.schemas import to_model
from claims_extract.validators import cross_checks, npi_check_digit, npi_valid
from claims_extract.verify import evidence_ok


@pytest.mark.parametrize("raw,want", [
    ("03 14 2026", "2026-03-14"), ("2026-03-14", "2026-03-14"), ("03/14/26", "2026-03-14"),
    ("March 14, 2026", "2026-03-14"), ("Mar 14 2026", "2026-03-14"), ("10/03/41", "1941-10-03"),
    ("O3/l4/2O26", "2026-03-14"), ("02/30/2026", None), ("soon", None),
])
def test_dates(raw, want):
    assert normalize("date", raw) == want


@pytest.mark.parametrize("raw,want", [
    ("1250 00", "1250.00"), ("$1,250.00", "1250.00"), ("USD 1,250.00", "1250.00"), ("1l16.81", "1116.81"),
    ("123,20", "123.20"), ("12.5", "12.50"), ("abc", None),
])
def test_money(raw, want):
    assert normalize("money", raw) == want


def test_codes_and_ids():
    assert normalize("icd_list", "A. E11.9   B. I10") == "E11.9,I10"
    assert normalize("icd_list", ["E119", "S52501A"]) == "E11.9,S52.501A"
    assert normalize("hcpcs", "EO6O1") == "E0601"
    assert normalize("hcpcs", "E431") is None
    assert normalize("ein", "12 3456789") == "12-3456789"
    assert normalize("member_id", "PCH99207O741") == "PCH992070741"
    assert normalize("member_id", "NG1ZA345678") == "NG12A345678"
    assert normalize("name", "Jane Doe") == "DOE, JANE"
    assert normalize("name", "doe, jane") == "DOE, JANE"
    assert normalize("pos", "8l") == "81"
    assert normalize("sex", "Female") == "F"
    assert normalize("text", "null") is None


def test_npi_check_digit():
    assert npi_valid("1234567893")  # CMS's published example
    assert not npi_valid("1234567890")
    assert npi_valid("123456789" + npi_check_digit("123456789"))


def test_cross_checks_claim():
    v = {"total_charge": "30.00", "lines[0].charge": "10.00", "lines[1].charge": "20.00",
         "patient_dob": "1960-01-01", "lines[0].date_of_service": "2026-01-01",
         "diagnosis_codes": "E11.9", "lines[0].dx_pointer": "AB"}
    checks = {c.name: c for c in cross_checks("claim", v)}
    assert checks["charges_sum_to_total"].ok and checks["charges_sum_to_total"].strong
    assert checks["dob_before_dos[0]"].ok
    assert not checks["pointer_in_range[0]"].ok


def test_row_math_vouches_only_when_lines_reach_subtotal():
    v = {"lines[0].quantity": "2", "lines[0].unit_price": "5.00", "lines[0].amount": "10.00",
         "subtotal": "99.00", "total": "99.00"}
    line = next(c for c in cross_checks("invoice", v) if c.name == "line_math[0]")
    assert line.ok and not line.strong
    v["subtotal"] = v["total"] = "10.00"
    line = next(c for c in cross_checks("invoice", v) if c.name == "line_math[0]")
    assert line.strong


def test_evidence_allows_ocr_swaps_but_not_inventions():
    page = "NPI 12O4567B93  DOB 04 12 1961  TOTAL $ 1250 00"
    assert evidence_ok("npi", "1204567893", page)
    assert evidence_ok("date", "1961-04-12", page)
    assert evidence_ok("money", "1250.00", page)
    assert not evidence_ok("money", "250.00", page)
    assert not evidence_ok("npi", "1999999999", page)


def test_schema_validity(docs):
    for d in docs:
        model, err = to_model(d.doc_type, d.fields)
        assert err is None, (d.doc_id, err)
    bad = dict(docs[0].fields)
    bad["lines[0].code"] = "ZZZ"
    assert to_model(docs[0].doc_type, bad)[0] is None
