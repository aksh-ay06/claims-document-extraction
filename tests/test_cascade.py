import pytest

from claims_extract.cascade import Pipeline
from claims_extract.evals import LabelledDoc, run_eval
from claims_extract.llm import ScriptedCaller, Usage

from conftest import truth_answer


def labelled(docs):
    return [LabelledDoc(d.doc_id, d.doc_type, d.text, d.fields, d.layout, d.noise, tuple(d.tags)) for d in docs]


def test_rules_vouch_for_total_by_arithmetic(docs):
    caller = ScriptedCaller(lambda *a: pytest.fail("no model call expected"))
    d = next(x for x in docs if x.noise == "clean" and x.layout != "D" and not x.tags and x.doc_type == "claim"
             and "lines[1].charge" in x.fields)
    # Rules settle what arithmetic vouches for; everything else still needs a second reader.
    result = Pipeline(caller).run(d.doc_id, d.doc_type, d.text, "rules")
    assert result.fields["total_charge"].level == "HIGH"


def test_cheap_agreement_skips_strong(docs, oracle):
    d = next(x for x in docs if x.noise == "clean" and x.layout != "D" and not x.tags)
    result = Pipeline(oracle).run(d.doc_id, d.doc_type, d.text, "cascade")
    assert oracle.calls == [("cheap", "extract-v1")]
    assert not result.review_paths
    assert all(f.value == d.fields.get(p) for p, f in result.fields.items())


@pytest.mark.parametrize("strategy,prompt", [("cascade", "extract-v1"), ("cascade-resolve", "resolve-v1")])
def test_referring_npi_mixup_goes_to_strong_then_accepted(docs, strategy, prompt):
    d = next(x for x in docs if "referring_npi_distractor" in x.tags and x.layout == "A" and x.noise == "clean")
    import re
    ref = re.search(r"17b\. NPI (\d{10})", d.text).group(1)
    caller = ScriptedCaller(truth_answer(docs, cheap_wrong={(d.doc_id, "billing_npi"): ref}))
    result = Pipeline(caller).run(d.doc_id, d.doc_type, d.text, strategy)
    f = result.fields["billing_npi"]
    assert ("strong", prompt) in caller.calls
    assert f.status == "accepted" and f.value == d.fields["billing_npi"] and f.source == "strong"
    assert f.candidates["cheap"] == ref


def test_unsettled_field_goes_to_review(docs):
    d = next(x for x in docs if x.layout == "D" and x.noise == "clean" and x.doc_type == "claim")
    wrong = {(d.doc_id, "member_id"): "PCH000000000"}
    caller = ScriptedCaller(truth_answer(docs, cheap_wrong=wrong, strong_wrong=wrong))
    result = Pipeline(caller).run(d.doc_id, d.doc_type, d.text, "cascade")
    f = result.fields["member_id"]
    assert f.status == "review" and "not_on_page" in f.reasons


def test_printed_total_mismatch_is_flagged_not_fixed(docs, oracle):
    d = next(x for x in docs if "printed_total_mismatch" in x.tags)
    total = "total_charge" if d.doc_type == "claim" else "total"
    result = Pipeline(oracle).run(d.doc_id, d.doc_type, d.text, "cascade")
    assert result.fields[total].status == "review"
    assert result.fields[total].value == d.fields[total]


def test_strong_only_answers_asked_paths(docs):
    d = next(x for x in docs if x.layout == "D" and x.noise == "clean" and x.doc_type == "claim")
    base = truth_answer(docs)

    def answer(tier, pv, user, model):
        out = base(tier, pv, user, model)
        if pv == "resolve-v1":
            out["fields"].append({"path": "billing_npi", "value": "0000000000", "evidence": None})
        if tier.name == "cheap":
            out["lines"] = []
        return out
    result = Pipeline(ScriptedCaller(answer)).run(d.doc_id, d.doc_type, d.text, "cascade-resolve")
    assert result.fields["billing_npi"].value == d.fields["billing_npi"]


def test_failed_call_leaves_fields_for_review(docs):
    d = next(x for x in docs if x.layout == "D")
    result = Pipeline(ScriptedCaller(lambda *a: None)).run(d.doc_id, d.doc_type, d.text, "cascade")
    assert result.review_paths and all(c.error for c in result.calls)


def test_cost_accounting():
    u = Usage(input_tokens=1_000_000, output_tokens=1_000_000)
    assert u.cost("claude-haiku-5-5") == pytest.approx(0.60)
    assert u.cost("claude-opus-5-5") == pytest.approx(24.0)


def test_eval_oracle_cascade_has_no_silent_errors(docs, oracle):
    report = run_eval(labelled(docs), Pipeline(oracle), "cascade")
    s = report["summary"]
    assert s["silent_errors"] == 0
    assert s["field_accuracy"] > 0.99
    assert 0 < s["strong_skip_rate"] < 1


def test_eval_rules_baseline_shows_silent_errors(docs):
    report = run_eval(labelled(docs), Pipeline(), "rules")
    assert report["summary"]["silent_errors"] > 0
    assert report["summary"]["cost_per_doc_usd"] == 0


def test_full_strong_read_does_not_override_settled_fields(docs):
    """The strong model reads the whole page, but only its readings of open fields count."""
    d = next(x for x in docs if "referring_npi_distractor" in x.tags and x.layout == "A" and x.noise == "clean")
    import re
    ref = re.search(r"17b\. NPI (\d{10})", d.text).group(1)
    caller = ScriptedCaller(truth_answer(docs, cheap_wrong={(d.doc_id, "billing_npi"): ref},
                                         strong_wrong={(d.doc_id, "member_id"): "LKV-00000000"}))
    result = Pipeline(caller).run(d.doc_id, d.doc_type, d.text, "cascade")
    assert result.fields["member_id"].value == d.fields["member_id"]
    assert result.fields["member_id"].source != "strong"


def test_reference_numbers_fix_unambiguous_ocr_swaps():
    from claims_extract.normalize import normalize
    assert normalize("text_id", "1NV-485045") == "INV-485045"
    assert normalize("text_id", "ACCT-GO530") == "ACCT-60530"
    assert normalize("text_id", "GRP-AB12CD") == "GRP-AB12CD"  # not a numeric reference: left alone
    assert normalize("text_id", "IV-26686") == "IV-26686"      # a dropped character can't be fixed
