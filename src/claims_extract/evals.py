"""Score strategies on a labelled set.

Metrics, per strategy:
- field_accuracy: final value (accepted or flagged) equals the label, over every labelled field
  plus any extra field a strategy invented.
- auto_accept_rate: share of fields accepted without review.
- silent_error_rate: share of accepted fields that are wrong. This is the number that matters in
  production: a flagged wrong value costs a reviewer a minute; an accepted one pays a claim wrong.
- review_rate, docs_fully_automatic: how much work is left for people.
- schema_valid_rate: the final values validate as a Claim / Invoice.
- cost per document, model calls per document, strong_skip_rate (cascade: docs that never reached
  the strong model), latency.
"""

from __future__ import annotations

import json
import statistics
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .cascade import Pipeline
from .schemas import LINE_PATH, field_key


@dataclass
class LabelledDoc:
    doc_id: str
    doc_type: str
    text: str
    fields: dict[str, str | None]
    layout: str = "?"
    noise: str = "?"
    tags: tuple[str, ...] = ()


def load_set(name: str, root: Path = Path(".")) -> list[LabelledDoc]:
    """A generated set under data/<name>/, or `corrections` (reviewed documents)."""
    if name == "corrections":
        path = root / "evals" / "corrections.jsonl"
        rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x] if path.exists() else []
        return [LabelledDoc(r["doc_id"], r["doc_type"], r["text"], r["fields"], tags=("reviewed",)) for r in rows]
    base = root / "data" / name
    out = []
    for line in (base / "labels.jsonl").read_text(encoding="utf-8").splitlines():
        r = json.loads(line)
        text = (base / "docs" / f"{r['doc_id']}.txt").read_text(encoding="utf-8")
        out.append(LabelledDoc(r["doc_id"], r["doc_type"], text, r["fields"], r["layout"], r["noise"], tuple(r["tags"])))
    return out


def score_doc(doc: LabelledDoc, result) -> list[dict]:
    """One row per field: correct?, accepted?"""
    rows = []
    paths = list(doc.fields) + [p for p in result.fields if p not in doc.fields]
    for p in paths:
        gold = doc.fields.get(p)
        fr = result.fields.get(p)
        pred = fr.value if fr else None
        if p not in doc.fields and pred is None:
            continue  # a line field the label doesn't have and the strategy left empty
        rows.append({"path": p, "key": field_key(p), "gold": gold, "pred": pred, "correct": pred == gold,
                     "accepted": bool(fr) and fr.status == "accepted", "source": fr.source if fr else None})
    return rows


def _rate(n: int, d: int) -> float | None:
    return round(n / d, 4) if d else None


def summarize(per_doc: list[dict]) -> dict:
    fields = [f for d in per_doc for f in d["fields"]]
    accepted = [f for f in fields if f["accepted"]]
    costs = [d["cost_usd"] for d in per_doc]
    lat = sorted(d["latency_ms"] for d in per_doc)
    n = len(per_doc)
    return {
        "docs": n,
        "fields": len(fields),
        "field_accuracy": _rate(sum(f["correct"] for f in fields), len(fields)),
        "auto_accept_rate": _rate(len(accepted), len(fields)),
        "silent_errors": sum(not f["correct"] for f in accepted),
        "silent_error_rate": _rate(sum(not f["correct"] for f in accepted), len(accepted)),
        "review_rate": _rate(len(fields) - len(accepted), len(fields)),
        "docs_fully_automatic": _rate(sum(not d["review_paths"] for d in per_doc), n),
        "doc_exact": _rate(sum(all(f["correct"] for f in d["fields"]) for d in per_doc), n),
        "schema_valid_rate": _rate(sum(d["schema_valid"] for d in per_doc), n),
        "cost_per_doc_usd": round(sum(costs) / n, 6) if n else None,
        "cost_total_usd": round(sum(costs), 4),
        "cheap_calls_per_doc": _rate(sum(d["tiers"].count("cheap") for d in per_doc), n),
        "strong_calls_per_doc": _rate(sum(d["tiers"].count("strong") for d in per_doc), n),
        "strong_skip_rate": _rate(sum("strong" not in d["tiers"] for d in per_doc), n),
        "latency_p50_ms": round(statistics.median(lat), 1) if lat else None,
        "latency_p95_ms": round(lat[min(len(lat) - 1, int(0.95 * len(lat)))], 1) if lat else None,
        "call_errors": sum(d["call_errors"] for d in per_doc),
    }


def breakdown(per_doc: list[dict], key: str) -> dict:
    groups: dict[str, list] = defaultdict(list)
    for d in per_doc:
        groups[str(d[key])].append(d)
    return {k: {m: s[m] for m in ("docs", "field_accuracy", "silent_error_rate", "review_rate", "cost_per_doc_usd")}
            for k, v in sorted(groups.items()) if (s := summarize(v))}


def by_field(per_doc: list[dict]) -> dict:
    c: dict[str, Counter] = defaultdict(Counter)
    for d in per_doc:
        for f in d["fields"]:
            k = c[f"{d['doc_type']}.{f['key']}"]
            k["n"] += 1
            k["correct"] += f["correct"]
            k["accepted"] += f["accepted"]
            k["silent"] += f["accepted"] and not f["correct"]
    return {k: {"n": v["n"], "accuracy": _rate(v["correct"], v["n"]), "auto": _rate(v["accepted"], v["n"]),
                "silent": v["silent"]} for k, v in sorted(c.items())}


def run_eval(docs: list[LabelledDoc], pipeline: Pipeline, strategy: str, progress=None) -> dict:
    per_doc = []
    for i, doc in enumerate(docs):
        result = pipeline.run(doc.doc_id, doc.doc_type, doc.text, strategy)
        per_doc.append({
            "doc_id": doc.doc_id, "doc_type": doc.doc_type, "layout": doc.layout, "noise": doc.noise,
            "tags": list(doc.tags), "fields": score_doc(doc, result), "review_paths": result.review_paths,
            "cost_usd": result.cost_usd, "latency_ms": result.latency_ms, "tiers": result.tiers_called,
            "schema_valid": result.schema_valid, "call_errors": sum(c.error is not None for c in result.calls),
        })
        if progress:
            progress(i + 1, len(docs))
    for d in per_doc:
        d["unseen_layout"] = "unseen_layout" in d["tags"]
    return {"strategy": strategy, "summary": summarize(per_doc),
            "by_doc_type": breakdown(per_doc, "doc_type"), "by_noise": breakdown(per_doc, "noise"),
            "by_layout": breakdown(per_doc, "layout"), "by_field": by_field(per_doc), "docs": per_doc}


def save(report: dict, set_name: str, out_dir: Path = Path("evals/results"), meta: dict | None = None) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    path = out_dir / f"{set_name}_{report['strategy']}_{stamp}.json"
    path.write_text(json.dumps({"set": set_name, "meta": meta or {}, **report}, indent=1), encoding="utf-8")
    return path


COLUMNS = [("field_accuracy", "Field accuracy", "%"), ("silent_error_rate", "Silent errors", "%"),
           ("review_rate", "Fields to review", "%"), ("docs_fully_automatic", "Docs fully automatic", "%"),
           ("schema_valid_rate", "Schema valid", "%"), ("cost_per_doc_usd", "Cost / doc", "$"),
           ("strong_calls_per_doc", "Opus calls / doc", "x"), ("latency_p50_ms", "p50 latency", "ms")]


def _fmt(v, unit: str) -> str:
    if v is None:
        return "n/a"
    return {"%": f"{100 * v:.1f}%", "$": f"${v:.4f}", "x": f"{v:.2f}", "ms": f"{v / 1000:.1f}s"}[unit]


def table(reports: list[dict]) -> str:
    head = "| Strategy | " + " | ".join(c[1] for c in COLUMNS) + " |"
    sep = "|---" * (len(COLUMNS) + 1) + "|"
    rows = [f"| {r['strategy']} | " + " | ".join(_fmt(r["summary"][k], u) for k, _, u in COLUMNS) + " |"
            for r in reports]
    return "\n".join([head, sep, *rows])
