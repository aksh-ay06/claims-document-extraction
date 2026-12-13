"""Review queue in SQLite, and the corrections loop back into the eval set.

Each extracted document is stored with its result. A person reviews the flagged fields (and may
change any field); the reviewed values become a labelled example in evals/corrections.jsonl, and
each changed field is recorded in `corrections` with the tier whose value was wrong.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .normalize import normalize
from .schemas import LINE_PATH, kind_of, to_model

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    doc_id TEXT PRIMARY KEY,
    doc_type TEXT NOT NULL,
    set_name TEXT,
    text TEXT NOT NULL,
    image_path TEXT,
    strategy TEXT NOT NULL,
    status TEXT NOT NULL,          -- auto_accepted | needs_review | reviewed
    result_json TEXT NOT NULL,
    cost_usd REAL NOT NULL,
    created_at TEXT NOT NULL,
    reviewed_at TEXT,
    reviewer TEXT
);
CREATE TABLE IF NOT EXISTS corrections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_id TEXT NOT NULL,
    path TEXT NOT NULL,
    before TEXT,
    after TEXT,
    source TEXT,                   -- the tier whose value the reviewer changed
    was_flagged INTEGER NOT NULL,  -- 0: the field had been accepted automatically (a silent error)
    reviewer TEXT,
    ts TEXT NOT NULL
);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: Path | str = "data/review.sqlite",
                 corrections_path: Path | str = "evals/corrections.jsonl"):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.corrections_path = Path(corrections_path)
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)

    def save(self, result, text: str, image_path: str | None = None, set_name: str | None = None) -> None:
        status = "needs_review" if result.review_paths else "auto_accepted"
        self.conn.execute(
            "INSERT OR REPLACE INTO documents (doc_id, doc_type, set_name, text, image_path, strategy, status,"
            " result_json, cost_usd, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (result.doc_id, result.doc_type, set_name, text, image_path, result.strategy, status,
             json.dumps(result.to_dict()), result.cost_usd, now()))
        self.conn.commit()

    def get(self, doc_id: str) -> dict | None:
        row = self.conn.execute("SELECT * FROM documents WHERE doc_id = ?", (doc_id,)).fetchone()
        if row is None:
            return None
        doc = dict(row)
        doc["result"] = json.loads(doc.pop("result_json"))
        return doc

    def queue(self, status: str | None = "needs_review") -> list[dict]:
        sql = "SELECT doc_id, doc_type, set_name, status, cost_usd, result_json, created_at FROM documents"
        args: tuple = ()
        if status:
            sql += " WHERE status = ?"
            args = (status,)
        rows = []
        for r in self.conn.execute(sql + " ORDER BY created_at, doc_id", args):
            result = json.loads(r["result_json"])
            rows.append({"doc_id": r["doc_id"], "doc_type": r["doc_type"], "set_name": r["set_name"],
                         "status": r["status"], "cost_usd": r["cost_usd"],
                         "n_review": len(result["review_paths"]), "n_fields": len(result["fields"])})
        return rows

    def stats(self) -> dict:
        row = self.conn.execute(
            "SELECT COUNT(*) n, SUM(status='auto_accepted') auto, SUM(status='needs_review') pending,"
            " SUM(status='reviewed') reviewed, COALESCE(SUM(cost_usd), 0) cost FROM documents").fetchone()
        corr = self.conn.execute(
            "SELECT COUNT(*) n, COALESCE(SUM(was_flagged = 0), 0) silent FROM corrections").fetchone()
        return {**dict(row), "corrections": corr["n"], "silent_corrections": corr["silent"]}

    def correction_stats(self) -> list[dict]:
        sql = ("SELECT path, source, was_flagged, COUNT(*) n FROM corrections "
               "GROUP BY path, source, was_flagged ORDER BY n DESC")
        return [dict(r) for r in self.conn.execute(sql)]

    def submit_review(self, doc_id: str, values: dict[str, str], reviewer: str = "reviewer") -> dict:
        """Apply a reviewer's values (raw input, normalized here). Returns the corrections made."""
        doc = self.get(doc_id)
        if doc is None:
            raise KeyError(doc_id)
        result, doc_type = doc["result"], doc["doc_type"]
        for path in values:  # a line item the extractors missed, added by the reviewer
            if path not in result["fields"] and LINE_PATH.match(path) and values[path] not in (None, ""):
                kind_of(doc_type, path)  # raises KeyError for an unknown line field
                result["fields"][path] = {"path": path, "value": None, "status": "review", "source": None,
                                          "level": "LOW", "reasons": ["added_by_reviewer"], "support": [],
                                          "candidates": {}}
        final: dict[str, str | None] = {}
        changes = []
        bad = {}
        for path, field in result["fields"].items():
            raw = values.get(path, field["value"])
            value = normalize(kind_of(doc_type, path), raw) if raw not in (None, "") else None
            if raw not in (None, "") and value is None:
                bad[path] = raw
                continue
            final[path] = value
            if value != field["value"]:
                changes.append({"path": path, "before": field["value"], "after": value,
                                "source": field["source"], "was_flagged": field["status"] == "review"})
        if bad:
            raise ValueError(f"values that don't parse: {bad}")
        ts = now()
        for c in changes:
            self.conn.execute(
                "INSERT INTO corrections (doc_id, path, before, after, source, was_flagged, reviewer, ts)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (doc_id, c["path"], c["before"], c["after"], c["source"], int(c["was_flagged"]), reviewer, ts))
        for path, field in result["fields"].items():
            if path in final:
                field["value"] = final[path]
                field["status"] = "accepted" if field["status"] == "accepted" else "reviewed"
        result["review_paths"] = []
        _, result["schema_error"] = to_model(doc_type, final)
        result["schema_valid"] = result["schema_error"] is None
        self.conn.execute(
            "UPDATE documents SET status='reviewed', result_json=?, reviewed_at=?, reviewer=? WHERE doc_id=?",
            (json.dumps(result), ts, reviewer, doc_id))
        self.conn.commit()
        self._append_label(doc, final, changes, reviewer, ts)
        return {"doc_id": doc_id, "changes": changes, "schema_valid": result["schema_valid"]}

    def _append_label(self, doc: dict, final: dict, changes: list, reviewer: str, ts: str) -> None:
        """A reviewed document is a labelled example: it joins the eval set as `corrections`."""
        self.corrections_path.parent.mkdir(parents=True, exist_ok=True)
        row = {"doc_id": doc["doc_id"], "doc_type": doc["doc_type"], "text": doc["text"],
               "fields": final,
               "source_set": doc["set_name"], "strategy": doc["strategy"],
               "corrected_paths": [c["path"] for c in changes], "reviewer": reviewer, "reviewed_at": ts}
        existing = []
        if self.corrections_path.exists():
            existing = [json.loads(x) for x in self.corrections_path.read_text(encoding="utf-8").splitlines() if x]
        existing = [e for e in existing if e["doc_id"] != doc["doc_id"]]  # a re-review replaces the label
        existing.append(row)
        self.corrections_path.write_text("".join(json.dumps(e) + "\n" for e in existing), encoding="utf-8")
