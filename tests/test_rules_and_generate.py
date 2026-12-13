from claims_extract.generate import generate, ocr_noise
from claims_extract.rules import extract


def test_generation_is_seeded():
    a, b = generate(10, 3), generate(10, 3)
    assert [d.text for d in a] == [d.text for d in b]
    assert [d.text for d in generate(10, 4)] != [d.text for d in a]


def test_noise_levels():
    import random
    text = "NPI 1234567893 TOTAL 1250.00\n" * 20
    assert ocr_noise(text, "clean", random.Random(0)) == text
    assert ocr_noise(text, "heavy", random.Random(0)) != text


def test_rules_exact_on_clean_known_layouts():
    for d in generate(200, 3):  # layouts A-C only
        r = extract(d.doc_type, d.clean_text)
        for path, gold in d.fields.items():
            assert r.values.get(path, "MISSING") == gold, (d.doc_id, d.layout, path)


def test_rules_mark_blank_fields_absent():
    page = ("1a. INSURED'S I.D. NUMBER          PCH123456789\n"
            "11. INSURED'S POLICY GROUP OR FECA NUMBER\n")
    r = extract("claim", page)
    assert r.values["group_number"] is None and "group_number" in r.absent


def test_rules_have_no_opinion_on_unseen_layout():
    d = next(x for x in generate(60, 11, unseen_share=1.0) if x.doc_type == "claim")
    assert d.layout == "D"
    assert "member_id" not in extract("claim", d.clean_text).values
