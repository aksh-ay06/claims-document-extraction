"""Command line: `extract data generate | run | batch | eval | report | corrections | serve`."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .cascade import STRATEGIES, Pipeline

SETS = {  # name: (seed, n, unseen layout share)
    "dev": (7, 60, 0.0),
    "heldout": (11, 60, 0.25),
}
MODES = ("live", "record", "replay", "auto")


def make_pipeline(strategy: str, mode: str, set_name: str | None) -> Pipeline:
    if strategy == "rules":
        return Pipeline()
    from .llm import AnthropicCaller, Cassette
    cassette = Cassette(Path("evals/cassettes") / f"{set_name or 'adhoc'}.jsonl") if mode != "live" else None
    return Pipeline(AnthropicCaller(cassette, mode))


def cmd_generate(a) -> None:
    from .generate import generate, write_set
    seed, n, unseen = SETS.get(a.set, (a.seed, a.n, a.unseen_share))
    seed, n = a.seed or seed, a.n or n
    unseen = a.unseen_share if a.unseen_share is not None else unseen
    docs = generate(n, seed, unseen_share=unseen)
    write_set(docs, Path("data") / a.set, seed, images=not a.no_images)
    kinds = {t: sum(d.doc_type == t for d in docs) for t in ("claim", "invoice")}
    print(f"data/{a.set}: {n} documents (seed {seed}) {kinds}, unseen-layout share {unseen}")


def cmd_run(a) -> None:
    text = Path(a.path).read_text(encoding="utf-8")
    result = make_pipeline(a.strategy, a.mode, None).run(Path(a.path).stem, a.type, text, a.strategy)
    if a.json:
        print(json.dumps(result.to_dict(), indent=1))
        return
    for p, f in result.fields.items():
        mark = "  " if f.status == "accepted" else "? "
        why = f"  [{', '.join(f.reasons)}]" if f.status == "review" else ""
        print(f"{mark}{p:28} {str(f.value):36} {f.source or '-':7}{why}")
    print(f"\n{len(result.review_paths)} to review · tiers {result.tiers_called or ['rules']} · "
          f"${result.cost_usd:.4f} · schema valid {result.schema_valid}")


def cmd_batch(a) -> None:
    from .evals import load_set
    from .store import Store
    store = Store(a.db)
    pipeline = make_pipeline(a.strategy, a.mode, a.set)
    docs = load_set(a.set)[: a.limit]
    for doc in docs:
        result = pipeline.run(doc.doc_id, doc.doc_type, doc.text, a.strategy)
        image = Path("data") / a.set / "docs" / f"{doc.doc_id}.png"
        store.save(result, doc.text, str(image.resolve()) if image.exists() else None, a.set)
    s = store.stats()
    print(f"{len(docs)} documents into {a.db}: {s['auto']} accepted automatically, {s['pending']} need review, "
          f"${s['cost']:.4f}")


def cmd_eval(a) -> None:
    from .evals import load_set, run_eval, save, table
    strategies = list(STRATEGIES) if a.all else a.strategy
    docs = load_set(a.set)[: a.limit]
    reports = []
    for strategy in strategies:
        pipeline = make_pipeline(strategy, a.mode, a.set)
        report = run_eval(docs, pipeline, strategy,
                          progress=lambda i, n: print(f"\r{strategy}: {i}/{n}", end="", file=sys.stderr))
        print(file=sys.stderr)
        path = save(report, a.set, meta={"mode": a.mode, "limit": a.limit})
        print(f"{strategy}: {path}")
        reports.append(report)
    md = table(reports)
    print("\n" + md)
    if len(reports) > 1:
        out = Path("evals/results") / f"{a.set}_summary.md"
        out.write_text(f"# {a.set} ({len(docs)} documents, mode {a.mode})\n\n{md}\n", encoding="utf-8")
        print(f"\n{out}")


def cmd_report(a) -> None:
    """Latest saved result per strategy for a set, as one table."""
    from .evals import table
    latest: dict[str, dict] = {}
    for p in sorted(Path("evals/results").glob(f"{a.set}_*.json")):
        r = json.loads(p.read_text(encoding="utf-8"))
        latest[r["strategy"]] = r
    print(table([latest[s] for s in STRATEGIES if s in latest]))


def cmd_corrections(a) -> None:
    from .store import Store
    for r in Store(a.db).correction_stats():
        print(f"{r['n']:4}  {r['path']:28} from {r['source'] or '-':7} {'flagged' if r['was_flagged'] else 'SILENT'}")


def cmd_serve(a) -> None:
    import os
    import uvicorn
    os.environ["EXTRACT_DB"] = a.db
    if a.corrections:
        os.environ["EXTRACT_CORRECTIONS"] = a.corrections
    uvicorn.run("claims_extract.api:app", host=a.host, port=a.port)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="extract", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    data = sub.add_parser("data").add_subparsers(dest="data_cmd", required=True)
    g = data.add_parser("generate", help="write a synthetic labelled set to data/<set>/")
    g.add_argument("--set", default="dev")
    g.add_argument("--seed", type=int)
    g.add_argument("--n", type=int)
    g.add_argument("--unseen-share", type=float)
    g.add_argument("--no-images", action="store_true")
    g.set_defaults(fn=cmd_generate)

    r = sub.add_parser("run", help="extract one OCR text file")
    r.add_argument("path")
    r.add_argument("--type", required=True, choices=("claim", "invoice"))
    r.add_argument("--strategy", default="cascade", choices=STRATEGIES)
    r.add_argument("--mode", default="live", choices=MODES)
    r.add_argument("--json", action="store_true")
    r.set_defaults(fn=cmd_run)

    b = sub.add_parser("batch", help="extract a set into the review queue")
    b.add_argument("--set", default="dev")
    b.add_argument("--strategy", default="cascade", choices=STRATEGIES)
    b.add_argument("--mode", default="auto", choices=MODES)
    b.add_argument("--limit", type=int)
    b.add_argument("--db", default="data/review.sqlite")
    b.set_defaults(fn=cmd_batch)

    e = sub.add_parser("eval", help="score strategies on a labelled set")
    e.add_argument("--set", default="dev")
    e.add_argument("--strategy", nargs="+", default=["cascade"], choices=STRATEGIES)
    e.add_argument("--all", action="store_true", help="every strategy")
    e.add_argument("--mode", default="auto", choices=MODES,
                   help="auto: replay recorded responses, call the API for the rest (and record)")
    e.add_argument("--limit", type=int)
    e.set_defaults(fn=cmd_eval)

    rp = sub.add_parser("report", help="table of the latest saved result per strategy")
    rp.add_argument("--set", default="dev")
    rp.set_defaults(fn=cmd_report)

    c = sub.add_parser("corrections", help="reviewer corrections by field and tier")
    c.add_argument("--db", default="data/review.sqlite")
    c.set_defaults(fn=cmd_corrections)

    s = sub.add_parser("serve", help="review screen and API")
    s.add_argument("--db", default="data/review.sqlite")
    s.add_argument("--corrections", help="where reviewed labels go (default: evals/corrections.jsonl)")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8010)
    s.set_defaults(fn=cmd_serve)

    args = ap.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main()
