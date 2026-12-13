# Project Plan: Claims Document Extraction

Third project in the claims-operations portfolio, after
[coverage-policy-assistant](../coverage-policy-assistant) (grounded policy Q&A) and
[claims-triage-agent](../claims-triage-agent) (agent for pended claims). This one sits at the front
of the pipeline: paper and fax intake.

## Domain

Health insurance claims intake. Payers and their vendors still receive a share of professional
claims (CMS-1500) and supplier invoices as scans and faxes. Someone keys them into the claims system,
or an OCR + extraction step does and a person checks the uncertain fields.

## Evidence

- Optum, Senior AI/ML Engineer (healthcare document intelligence and automation):
  https://builtin.com/job/senior-ai-ml-engineer/9555837
- Field guide take-home pattern: "legal document AI workflow with a three-tier extraction cascade and
  an improvement-from-edits loop" and "full-stack document extraction combining OCR and LLM"
  (ai-engineering-field-guide, interview/questions/06-home-assignments.md).
- Field guide portfolio ideas, finance and legal: "invoice extraction and reconciliation tool",
  "document extraction review queue"; reference repo run-llama/template-workflow-extract-reconcile-invoice
  (typed schema, confidence, rationale, review UI).
- Form definition: NUCC 1500 Health Insurance Claim Form reference instruction manual (public),
  https://www.nucc.org (1500 Claim Form section)
- NPI check digit: CMS, "Requirements for NPI check digit" (Luhn with prefix 80840).

## Problem

- **User:** a claims intake specialist who today keys scanned claim forms and supplier invoices.
- **Input:** OCR text of one page (with OCR errors) and the page image.
- **Output:** validated JSON for the document; each field accepted automatically or sent to the
  specialist with the competing readings and the check that failed.
- **Failure modes:** OCR swaps (0/O, 1/l, 5/S, 8/B), wrong-but-plausible picks (referring NPI
  instead of billing NPI, date of birth instead of date of service), invented values for fields
  that are not on the page, "fixing" a printed total that doesn't add up.
- **Success check:** field accuracy at least as good as the strong model alone, with few silent
  errors (wrong values accepted without review), at a fraction of the strong model's cost.

## Selected project

Three-tier extraction cascade with deterministic verification and a review queue.

## Build plan

### First version

- Synthetic, seeded documents: CMS-1500 style claims and DME supplier invoices in three layouts,
  three OCR-noise levels, page images. A fourth layout appears only in the held-out set.
- Tier 0, rules: label-anchored regexes for the known layouts. Free.
- Tier 1, Claude Haiku 5.5: full extraction to a Pydantic schema, only when a field is unresolved.
- Tier 2, Claude Opus 5.5: only the fields still unresolved, with the earlier candidates and the
  failed checks.
- Verification, not model self-confidence: format checks (NPI check digit, ICD-10-CM and HCPCS
  shapes, dates), evidence (the value is printed on the page, allowing OCR swaps), arithmetic cross
  checks (line charges sum to the total), and agreement between independent tiers.
- Review screen: page image beside the fields; flagged fields first, with each tier's reading.
  Every reviewed document becomes a labelled eval example.

Won't do in v1: OCR itself (the input is OCR text), multi-page documents, sending page images to
the models, multi-user review.

### Technologies to demonstrate

- LLM: Anthropic SDK structured outputs (`messages.parse` with Pydantic), effort per tier,
  server-side refusal fallback on Opus.
- Evaluation: per-field accuracy, silent-error rate, review rate, schema validity, cost per document,
  strong-model skip rate; five strategies compared on the same documents.
- Tests: pytest for normalizers, validators, rules, routing (scripted model), scoring, API.
- Monitoring: JSONL logs per model call and per document.
- Reproducibility: recorded model responses (cassettes) so evals re-run in CI without an API key.
- Deployment/demo: FastAPI review screen, Dockerfile, GitHub Actions.
