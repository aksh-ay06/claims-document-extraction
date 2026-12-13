"""The live caller through the LLM gateway, with the real anthropic SDK over a stubbed HTTP
transport: no API calls. Through the gateway, a cached answer still reports the original call's
usage, so the cost logged must be the gateway's billed cost (x-gateway-cost-usd), not one computed
from tokens."""

import json

import anthropic
import httpx2
from pydantic import BaseModel

from claims_extract.llm import CHEAP, STRONG, AnthropicCaller


class Out(BaseModel):
    member_id: str | None


def stub(headers=None, status=200, seen=None):
    def handler(req):
        if seen is not None:
            seen.append(req)
        if status != 200:
            return httpx2.Response(status, json={"type": "error", "error": {"type": "rate_limit_error", "message": "x"}})
        msg = {"id": "msg_1", "type": "message", "role": "assistant", "model": json.loads(req.content)["model"],
               "content": [{"type": "text", "text": json.dumps({"member_id": "M1"})}],
               "stop_reason": "end_turn", "stop_sequence": None,
               "usage": {"input_tokens": 1000, "output_tokens": 100}}
        return httpx2.Response(200, json=msg, headers={"request-id": "req_1", **(headers or {})})
    return anthropic.Anthropic(api_key="k", base_url="http://gw", max_retries=0,
                               http_client=httpx2.Client(transport=httpx2.MockTransport(handler)))


def call(client, tier=CHEAP, log=None):
    return AnthropicCaller(mode="live", log_path=log, client=client)(tier, "v1", "system", "user", Out, doc_id="d1")


def test_gateway_cache_hit_logged_as_free(tmp_path):
    log = tmp_path / "calls.jsonl"
    r = call(stub({"x-gateway-cost-usd": "0", "x-gateway-cache": "exact"}), log=log)
    assert r.data == {"member_id": "M1"} and r.request_id == "req_1"
    assert r.cost_usd == 0.0 and r.cost_source == "gateway" and r.gateway_cache == "exact"
    assert r.usage.input_tokens == 1000  # the original call's usage, kept for the record
    row = json.loads(log.read_text(encoding="utf-8"))
    assert row["cost_usd"] == 0.0 and row["cost_source"] == "gateway" and row["gateway_cache"] == "exact"


def test_gateway_miss_uses_the_billed_cost(tmp_path):
    r = call(stub({"x-gateway-cost-usd": "0.000538", "x-gateway-cache": "miss"}))
    assert r.cost_usd == 0.000538 and r.gateway_cache == "miss"


def test_without_the_gateway_cost_comes_from_usage(tmp_path):
    r = call(stub())
    assert r.cost_source == "usage" and r.gateway_cache is None
    assert r.cost_usd == r.usage.cost("claude-haiku-5-5") > 0


def test_unparseable_gateway_cost_falls_back_to_usage(tmp_path):
    r = call(stub({"x-gateway-cost-usd": "n/a"}))
    assert r.cost_source == "usage" and r.cost_usd > 0


def test_strong_tier_still_sends_the_refusal_fallback_and_cheap_does_not(tmp_path):
    seen = []
    call(stub(seen=seen), tier=STRONG)
    call(stub(seen=seen), tier=CHEAP)
    strong, cheap = seen
    assert "server-side-fallback-2026-07-01" in strong.headers.get("anthropic-beta", "")
    assert json.loads(strong.content)["fallbacks"] == "default"
    assert "server-side-fallback" not in cheap.headers.get("anthropic-beta", "")
    assert "fallbacks" not in json.loads(cheap.content)


def test_api_errors_still_map_to_call_errors(tmp_path):
    r = call(stub(status=429))
    assert r.error == "rate_limited" and r.data is None
