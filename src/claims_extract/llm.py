"""Model tiers: Anthropic structured outputs, cost accounting, call logs, and recorded responses.

Recorded responses ("cassettes") let the eval re-run in CI with no API key and no spend: a live run
in `record` or `auto` mode saves each response keyed by the exact request; `replay` serves them back.
"""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from pydantic import BaseModel

from .schemas import FIELD_HELP, HEADER, LINE

ROOT = Path(__file__).resolve().parents[2]
PROMPTS_DIR = ROOT / "prompts"
EXTRACT_PROMPT = "extract-v1"
RESOLVE_PROMPT = "resolve-v1"
DOC_LABEL = {
    "claim": "CMS-1500 professional claim, or a portal export or fax of one",
    "invoice": "medical supplier (DME) invoice",
}

# USD per 1M tokens: input, output, cache read. Cache writes bill at 1.25x input (5-minute TTL).
# Haiku 5.5's rate is for prompts up to 100K tokens; these pages are ~1-2K.
PRICES = {
    "claude-opus-5-5": (4.00, 20.00, 0.20),
    "claude-sonnet-5-5": (2.00, 10.00, 0.10),
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
}
# Server-side refusal fallback is offered on these models only (not Haiku 5.5).
SERVER_FALLBACK = {"claude-opus-5-5", "claude-sonnet-5-5"}


@dataclass(frozen=True)
class Tier:
    name: str  # "cheap" | "strong"
    model: str
    effort: str


CHEAP = Tier("cheap", "claude-haiku-5-5", "low")
STRONG = Tier("strong", "claude-opus-5-5", "medium")


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    def cost(self, model: str) -> float:
        p_in, p_out, p_read = PRICES.get(model, PRICES[STRONG.model])
        return (self.input_tokens * p_in + self.cache_write_tokens * p_in * 1.25
                + self.cache_read_tokens * p_read + self.output_tokens * p_out) / 1_000_000


@dataclass
class CallResult:
    tier: str
    model: str  # the model that served the request (a fallback may differ from the one asked for)
    prompt_version: str
    data: dict | None  # the parsed structured output; None on refusal, truncation or error
    usage: Usage
    cost_usd: float
    latency_ms: float
    stop_reason: str | None
    from_cassette: bool = False
    request_id: str | None = None
    error: str | None = None
    cost_source: str = "usage"  # "gateway": the LLM gateway's billed cost (a cache hit costs $0)
    gateway_cache: str | None = None  # exact | semantic | miss | off | bypass, through the gateway

    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("data")
        return d


Caller = Callable[..., CallResult]  # (tier, prompt_version, system, user, output_model, doc_id) -> CallResult


def field_guide(doc_type: str) -> str:
    help_ = FIELD_HELP[doc_type]
    out = [f"- {k}: {help_[k]}" for k in HEADER[doc_type]]
    out.append("Each entry in lines:")
    out += [f"  - {k}: {help_[k]}" for k in LINE[doc_type]]
    return "\n".join(out)


def system_prompt(version: str, doc_type: str) -> str:
    template = (PROMPTS_DIR / f"{version.replace('-', '_')}.md").read_text(encoding="utf-8")
    return template.format(doc_label=DOC_LABEL[doc_type], field_guide=field_guide(doc_type))


def request_key(tier: Tier, prompt_version: str, system: str, user: str, output_model: type[BaseModel]) -> str:
    blob = json.dumps([tier.model, tier.effort, prompt_version, system, user, output_model.__name__])
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:32]


class Cassette:
    def __init__(self, path: Path):
        self.path = path
        self.records: dict[str, dict] = {}
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    rec = json.loads(line)
                    self.records[rec["key"]] = rec

    def get(self, key: str) -> dict | None:
        return self.records.get(key)

    def put(self, key: str, rec: dict) -> None:
        rec = {"key": key, **rec}
        self.records[key] = rec
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec) + "\n")


class MissingRecording(RuntimeError):
    pass


def log_call(path: Path | None, doc_id: str, result: CallResult, effort: str) -> None:
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    row = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "doc_id": doc_id,
           "effort": effort, **result.to_dict()}
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row) + "\n")


class AnthropicCaller:
    """Calls Claude with structured outputs. mode: live | record | replay | auto."""

    def __init__(self, cassette: Cassette | None = None, mode: str = "live",
                 log_path: Path | None = Path("logs/calls.jsonl"), client=None):
        if mode != "live" and cassette is None:
            raise ValueError(f"mode {mode!r} needs a cassette")
        self.cassette, self.mode, self.log_path, self._client = cassette, mode, log_path, client

    @property
    def client(self):
        if self._client is None:
            import anthropic
            self._client = anthropic.Anthropic()
        return self._client

    def __call__(self, tier: Tier, prompt_version: str, system: str, user: str,
                 output_model: type[BaseModel], doc_id: str = "") -> CallResult:
        key = request_key(tier, prompt_version, system, user, output_model)
        if self.cassette and self.mode in ("replay", "auto") and (rec := self.cassette.get(key)):
            usage = Usage(**rec["usage"])
            result = CallResult(tier.name, rec["model"], prompt_version, rec["data"], usage,
                                usage.cost(rec["model"]), rec["latency_ms"], rec["stop_reason"],
                                from_cassette=True, request_id=rec.get("request_id"), error=rec.get("error"))
            log_call(self.log_path, doc_id, result, tier.effort)
            return result
        if self.mode == "replay":
            raise MissingRecording(f"no recording for {doc_id} {tier.name} {prompt_version} ({key})")
        result = self._live(tier, prompt_version, system, user, output_model)
        if self.cassette and self.mode in ("record", "auto") and result.error is None:
            self.cassette.put(key, {"doc_id": doc_id, "tier": tier.name, "model": result.model,
                                    "effort": tier.effort, "prompt_version": prompt_version,
                                    "data": result.data, "usage": asdict(result.usage),
                                    "latency_ms": result.latency_ms, "stop_reason": result.stop_reason,
                                    "request_id": result.request_id, "error": result.error})
        log_call(self.log_path, doc_id, result, tier.effort)
        return result

    def _live(self, tier: Tier, prompt_version: str, system: str, user: str,
              output_model: type[BaseModel]) -> CallResult:
        import anthropic

        kwargs = dict(
            model=tier.model,
            max_tokens=16000,
            # Stable per doc type and prompt version; caches once the prefix passes the model's minimum.
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": user}],
            output_format=output_model,
            output_config={"effort": tier.effort},
        )
        t0 = time.perf_counter()
        if tier.model in SERVER_FALLBACK:
            # If the model declines, the API reruns the request on a fallback model in the same call.
            kwargs.update(betas=["server-side-fallback-2026-07-01"], fallbacks="default")
        try:
            # The raw response carries the LLM gateway's headers: through the gateway a cached answer
            # still reports the original call's usage, and x-gateway-cost-usd is what was billed.
            # (Every tier uses the beta parse for this; without betas it is the same request.)
            raw_api = getattr(self.client.beta.messages, "with_raw_response", None)
            if raw_api is not None:
                raw = raw_api.parse(**kwargs)
                resp, headers = raw.parse(), raw.headers
            else:
                resp, headers = self.client.beta.messages.parse(**kwargs), {}
        except anthropic.BadRequestError as e:
            return self._failed(tier, prompt_version, t0, f"bad_request: {e.message}")
        except anthropic.RateLimitError:
            return self._failed(tier, prompt_version, t0, "rate_limited")
        except anthropic.APIStatusError as e:
            return self._failed(tier, prompt_version, t0, f"api_error_{e.status_code}")
        except anthropic.APIConnectionError:
            return self._failed(tier, prompt_version, t0, "connection_error")
        latency = (time.perf_counter() - t0) * 1000
        u = resp.usage
        usage = Usage(u.input_tokens, u.output_tokens, getattr(u, "cache_read_input_tokens", 0) or 0,
                      getattr(u, "cache_creation_input_tokens", 0) or 0)
        served = resp.model if resp.model in PRICES else tier.model
        data = None
        error = None
        if resp.stop_reason in ("refusal", "max_tokens"):
            error = resp.stop_reason
        elif resp.parsed_output is None:
            error = "no_parsed_output"
        else:
            data = resp.parsed_output.model_dump()
        cost, source = usage.cost(served), "usage"
        try:
            cost, source = float(headers.get("x-gateway-cost-usd")), "gateway"
        except (TypeError, ValueError):
            pass
        return CallResult(tier.name, served, prompt_version, data, usage, cost, latency,
                          resp.stop_reason, request_id=getattr(resp, "_request_id", None), error=error,
                          cost_source=source, gateway_cache=headers.get("x-gateway-cache"))

    @staticmethod
    def _failed(tier: Tier, prompt_version: str, t0: float, error: str) -> CallResult:
        return CallResult(tier.name, tier.model, prompt_version, None, Usage(), 0.0,
                          (time.perf_counter() - t0) * 1000, None, error=error)


class ScriptedCaller:
    """For tests: answers from a function instead of the API, with fixed token counts."""

    def __init__(self, answer: Callable[[Tier, str, str, type[BaseModel]], dict | None],
                 usage: Usage | None = None):
        self.answer = answer
        self.usage = usage or Usage(input_tokens=1500, output_tokens=400)
        self.calls: list[tuple[str, str]] = []

    def __call__(self, tier: Tier, prompt_version: str, system: str, user: str,
                 output_model: type[BaseModel], doc_id: str = "") -> CallResult:
        self.calls.append((tier.name, prompt_version))
        data = self.answer(tier, prompt_version, user, output_model)
        return CallResult(tier.name, tier.model, prompt_version, data, self.usage,
                          self.usage.cost(tier.model), 1.0, "end_turn",
                          request_id=f"test_{uuid.uuid4().hex[:8]}", error=None if data else "no_parsed_output")
