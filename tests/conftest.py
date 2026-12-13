import json
import re

import pytest

from claims_extract.generate import generate
from claims_extract.llm import ScriptedCaller
from claims_extract.schemas import ResolveOut, unflatten


def truth_answer(docs, cheap_wrong: dict | None = None, strong_wrong: dict | None = None):
    """A scripted model that reads the true values, except the (doc_id, path) -> value overrides."""
    by_text = {d.text: d for d in docs}
    cheap_wrong, strong_wrong = cheap_wrong or {}, strong_wrong or {}

    def answer(tier, prompt_version, user, output_model):
        doc = by_text[re.search(r"<document>\n(.*)\n</document>", user, re.S).group(1)]
        wrong = cheap_wrong if tier.name == "cheap" else strong_wrong
        fields = {**doc.fields, **{p: v for (i, p), v in wrong.items() if i == doc.doc_id}}
        if output_model is ResolveOut:
            asks = json.loads(re.search(r"<fields>\n(.*)\n</fields>", user, re.S).group(1))
            return {"fields": [{"path": a["path"], "value": fields.get(a["path"]), "evidence": None} for a in asks]}
        data = unflatten(doc.doc_type, fields)
        if doc.doc_type == "claim":
            data["diagnosis_codes"] = (data["diagnosis_codes"] or "").split(",")
        return data
    return answer


@pytest.fixture(scope="session")
def docs():
    return generate(80, 5, unseen_share=0.25)


@pytest.fixture
def oracle(docs):
    return ScriptedCaller(truth_answer(docs))
