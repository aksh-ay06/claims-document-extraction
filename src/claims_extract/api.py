"""Review screen and HTTP API. Run: `uvicorn claims_extract.api:app` (or `extract serve`)."""

from __future__ import annotations

import os
import re
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from .cascade import STRATEGIES, Pipeline
from .llm import ROOT
from .schemas import help_for
from .store import Store

REASONS = {
    "not_on_page": "value not found on the page",
    "missing": "no value read",
    "unparseable": "reading doesn't parse",
    "ambiguous_match": "label matched more than once with different values",
    "quote_not_on_page": "the model's quote isn't on the page",
    "charges_sum_to_total": "line charges don't add up to the total",
    "dob_before_dos": "date of birth is not before the date of service",
    "pointer_in_range": "pointer refers to a diagnosis that isn't listed",
    "line_math": "quantity x unit price is not the amount",
    "lines_sum_to_subtotal": "line amounts don't add up to the subtotal",
    "subtotal_plus_tax_is_total": "subtotal + tax is not the total",
    "due_on_or_after_invoice": "due date is before the invoice date",
    "added_by_reviewer": "added by a reviewer",
}


def reason_text(reason: str) -> str:
    if reason.startswith("bad_format:"):
        return f"not a valid {reason.split(':', 1)[1]}"
    return REASONS.get(re.sub(r"\[\d+\]$", "", reason), reason)


class ExtractRequest(BaseModel):
    doc_type: str
    text: str
    doc_id: str | None = None
    strategy: str = "cascade"


def create_app(store: Store | None = None, pipeline: Pipeline | None = None) -> FastAPI:
    app = FastAPI(title="Claims document extraction")
    store = store or Store(os.environ.get("EXTRACT_DB", ROOT / "data" / "review.sqlite"),
                           os.environ.get("EXTRACT_CORRECTIONS", ROOT / "evals" / "corrections.jsonl"))
    templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
    templates.env.filters["reason"] = reason_text
    state = {"pipeline": pipeline}

    def render(request: Request, name: str, **ctx):
        return templates.TemplateResponse(request, name, {"stats": store.stats(), **ctx})

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    @app.get("/", include_in_schema=False)
    def home():
        return RedirectResponse("/queue")

    @app.get("/queue", response_class=HTMLResponse)
    def queue(request: Request, status: str = "needs_review"):
        headings = {"needs_review": "Needs review", "auto_accepted": "Accepted automatically", "reviewed": "Reviewed"}
        if status not in headings:
            raise HTTPException(400, f"unknown status {status!r}")
        return render(request, "queue.html", rows=store.queue(status), heading=headings[status], nav=status)

    @app.get("/docs/{doc_id}", response_class=HTMLResponse)
    def doc_page(request: Request, doc_id: str):
        doc = store.get(doc_id)
        if doc is None:
            raise HTTPException(404, "no such document")
        fields = list(doc["result"]["fields"].values())
        return render(request, "doc.html", doc=doc, nav=doc["status"],
                      flagged=[f for f in fields if f["status"] == "review"],
                      accepted=[f for f in fields if f["status"] != "review"],
                      help=lambda p: help_for(doc["doc_type"], p))

    @app.get("/docs/{doc_id}/image")
    def doc_image(doc_id: str):
        doc = store.get(doc_id)
        if not doc or not doc["image_path"] or not Path(doc["image_path"]).exists():
            raise HTTPException(404, "no image")
        return FileResponse(doc["image_path"], media_type="image/png")

    @app.post("/docs/{doc_id}/review")
    async def review(doc_id: str, request: Request):
        form = dict(await request.form())
        reviewer = str(form.pop("_reviewer", "") or "reviewer")
        try:
            store.submit_review(doc_id, {k: str(v) for k, v in form.items()}, reviewer)
        except KeyError:
            raise HTTPException(404, "no such document")
        except ValueError as e:
            raise HTTPException(422, str(e))
        waiting = store.queue("needs_review")
        return RedirectResponse(f"/docs/{waiting[0]['doc_id']}" if waiting else "/queue", status_code=303)

    @app.get("/corrections", response_class=HTMLResponse)
    def corrections(request: Request):
        rows = store.correction_stats()
        body = "".join(f"<tr><td><code>{r['path']}</code></td><td>{r['source']}</td>"
                       f"<td>{'flagged' if r['was_flagged'] else 'accepted automatically (silent error)'}</td>"
                       f"<td class=num>{r['n']}</td></tr>" for r in rows)
        table = (f"<table><thead><tr><th>Field</th><th>Tier whose value was changed</th><th>Was</th>"
                 f"<th class=num>Corrections</th></tr></thead><tbody>{body}</tbody></table>"
                 if rows else '<div class="empty">No corrections yet.</div>')
        page = templates.env.get_template("base.html").render(stats=store.stats(), nav="corrections")
        return HTMLResponse(page.replace("<main></main>", f"<main><h1>Corrections</h1>{table}</main>"))

    @app.post("/api/extract")
    def api_extract(req: ExtractRequest):
        if req.strategy not in STRATEGIES or req.doc_type not in ("claim", "invoice"):
            raise HTTPException(422, "bad strategy or doc_type")
        if state["pipeline"] is None:
            from .llm import AnthropicCaller
            state["pipeline"] = Pipeline(AnthropicCaller())
        import uuid
        doc_id = req.doc_id or f"api-{uuid.uuid4().hex[:8]}"
        result = state["pipeline"].run(doc_id, req.doc_type, req.text, req.strategy)
        store.save(result, req.text, set_name="api")
        return result.to_dict()

    @app.get("/api/docs/{doc_id}")
    def api_doc(doc_id: str):
        doc = store.get(doc_id)
        if doc is None:
            raise HTTPException(404, "no such document")
        return doc

    return app


app = create_app()
