import json

import pytest
from fastapi.testclient import TestClient

from claims_extract.api import create_app
from claims_extract.cascade import Pipeline
from claims_extract.llm import AnthropicCaller, Cassette, MissingRecording, Tier
from claims_extract.schemas import ClaimOut
from claims_extract.store import Store


@pytest.fixture
def setup(tmp_path, docs):
    store = Store(tmp_path / "r.sqlite", tmp_path / "corrections.jsonl")
    client = TestClient(create_app(store, Pipeline()))
    return store, client, tmp_path


def test_review_flow_writes_corrections_and_label(setup, docs):
    store, client, tmp = setup
    d = next(x for x in docs if x.doc_type == "claim" and x.noise == "heavy")
    r = client.post("/api/extract", json={"doc_type": "claim", "text": d.text, "doc_id": d.doc_id, "strategy": "rules"})
    assert r.status_code == 200 and r.json()["review_paths"]
    assert client.get("/queue").status_code == 200
    page = client.get(f"/docs/{d.doc_id}")
    assert page.status_code == 200 and "Needs review" in page.text

    values = {p: d.fields[p] or "" for p in r.json()["fields"] if p in d.fields}
    resp = client.post(f"/docs/{d.doc_id}/review", data={**values, "_reviewer": "pat"}, follow_redirects=False)
    assert resp.status_code == 303
    assert store.get(d.doc_id)["status"] == "reviewed"
    label = json.loads((tmp / "corrections.jsonl").read_text().splitlines()[0])
    assert label["doc_id"] == d.doc_id and label["reviewer"] == "pat"
    assert label["fields"]["member_id"] == d.fields["member_id"]
    assert store.stats()["corrections"] == len(label["corrected_paths"])
    assert client.get("/corrections").status_code == 200


def test_review_rejects_unparseable_value(setup, docs):
    store, client, _ = setup
    d = next(x for x in docs if x.doc_type == "claim")
    client.post("/api/extract", json={"doc_type": "claim", "text": d.text, "doc_id": d.doc_id, "strategy": "rules"})
    resp = client.post(f"/docs/{d.doc_id}/review", data={"patient_dob": "not a date", "_reviewer": "x"})
    assert resp.status_code == 422


def test_replay_mode_never_calls_api(tmp_path):
    caller = AnthropicCaller(Cassette(tmp_path / "c.jsonl"), mode="replay", log_path=None, client=object())
    with pytest.raises(MissingRecording):
        caller(Tier("cheap", "claude-haiku-5-5", "low"), "extract-v1", "sys", "user", ClaimOut)
