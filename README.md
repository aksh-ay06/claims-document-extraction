# Claims Document Extraction

[![tests](https://github.com/aksh-ay06/claims-document-extraction/actions/workflows/tests.yml/badge.svg)](https://github.com/aksh-ay06/claims-document-extraction/actions/workflows/tests.yml)
![Python](https://img.shields.io/badge/python-3.11%20%7C%203.12-blue)
![License](https://img.shields.io/badge/license-MIT-green)

Turns OCR'd health insurance claim forms (CMS-1500 style) and medical-supply invoices into
schema-validated JSON. A three-tier cascade (rules, then Claude Haiku 5.5, then Claude Opus 5.5)
checks every field. Fields no tier can settle go to a human review queue, and each review is added
to the evaluation set.

Part of an insurance-operations portfolio, with
[coverage-policy-assistant](https://github.com/aksh-ay06/coverage-policy-assistant) (retrieval over
coverage policy) and [claims-triage-agent](https://github.com/aksh-ay06/claims-triage-agent)
(agentic exception handling).

## Highlights

- **Opus-level accuracy for less.** The cascade matched Opus 5.5 run on every page (98.0–98.4%
  field accuracy) at **45% lower cost per document** on the dev set and **24% lower** on the
  held-out set. On clean scans the saving reaches **79%**.
- **Confidence the code can check.** Fields are accepted on check digits, on-page evidence,
  arithmetic across fields and agreement between independent readers, never on the model's own
  confidence score.
- **Measured against what reaches production unreviewed.** The main metric is the *silent error
  rate*: wrong values accepted without review. It is reported alongside accuracy, schema validity,
  review load and cost.
- **Reproducible evals.** Every model response from the live run is recorded, so CI re-scores
  each strategy without an API key.
- **Closed review loop.** Reviewer corrections are logged by field and by tier, and the reviewed
  documents become a labelled eval set.

![Review screen: page image on the left, flagged fields with each tier's reading and the failed check on the right](docs/review-screen.png)

## Contents

- [How it works](#how-it-works)
- [Results](#results)
- [Getting started](#getting-started)
- [Usage](#usage)
- [Review workflow and API](#review-workflow-and-api)
- [Project structure](#project-structure)
- [Design decisions](#design-decisions)
- [Limitations](#limitations)

## How it works

```
OCR text ─► Tier 0: rules ─► checks ─► settled? ──────────────────────────────► accept
                                         │ no
                                         ▼
            Tier 1: Claude Haiku 5.5 reads the page ─► checks + agreement ─► settled? ─► accept
                                                                               │ no
                                                                               ▼
            Tier 2: Claude Opus 5.5 reads the page; only its readings of open fields count
                                                                               │
                                               still unsettled ───────────────► review queue
```

**Tier 0, rules.** Regular expressions anchored on each form layout's field labels. Free and exact
on clean pages in known layouts.

**Tier 1, Claude Haiku 5.5** (low effort). A full structured extraction, through the Anthropic
structured-outputs API with a Pydantic schema.

**Tier 2, Claude Opus 5.5** (medium effort). Called only when a field is still unsettled. Its
readings count only for those fields; fields already accepted keep their values. Server-side
refusal fallback is enabled.

A field is **accepted** when it verifies at HIGH confidence, or at MEDIUM when two independent
tiers read the same value. Each level is assigned from checks:

| Check | What it verifies |
|---|---|
| Format | NPI check digit (Luhn, 80840 prefix), EIN, ICD-10-CM and HCPCS code shapes, payer member-ID patterns, place-of-service codes |
| Evidence | The value is printed on the page, allowing for common OCR swaps (O/0, l/1, S/5, B/8) |
| Arithmetic | Line charges sum to the claim total; invoice lines sum to the subtotal; subtotal + tax = total |
| Agreement | Two tiers read the same normalized value |

HIGH means format, evidence and a passing arithmetic check. A field failing any check is LOW and
moves up a tier.

Final output is validated against Pydantic models (`Claim`, `Invoice`), and the schema-valid rate is
reported for every run.

## Results

### Data

No public set of labelled claim forms exists, so the documents are generated from fixed seeds. All
people, payers and providers are fictional. The codes are real HCPCS Level II and ICD-10-CM codes.

| Set | Documents | Layouts | OCR noise |
|---|---|---|---|
| dev | 60 (36 claims, 24 invoices) | three known layouts | clean / light / heavy |
| held-out | 60 (37 claims, 23 invoices) | known layouts + 17 documents in an **unseen** narrative layout | clean / light / heavy |

Deliberate traps include:

- a referring-provider NPI printed next to the billing NPI;
- printed totals that don't add up (the label is the printed value, which must be flagged rather
  than "fixed");
- invoices with no tax line.

### Accuracy and cost

Live run on 13 December 2026. The full evaluation, all strategies on both sets, cost **$2.34**.

| Strategy | dev accuracy | dev silent errors | dev cost / doc | held-out accuracy | held-out silent errors | held-out cost / doc |
|---|---|---|---|---|---|---|
| Rules only | 85.9% | 4.9% | $0 | 64.2% | 4.3% | $0 |
| Haiku 5.5 only | 97.0% | 1.6% | $0.0004 | 97.4% | 1.2% | $0.0003 |
| Opus 5.5 only | 98.4% | 0.8% | $0.0109 | 98.4% | 0.8% | $0.0098 |
| **Cascade** | **98.0%** | **1.1%** | **$0.0060** | **98.4%** | **0.7%** | **$0.0074** |

- *Accuracy* counts every labelled field, accepted or flagged.
- *Silent errors* is the share of accepted fields that are wrong.
- The cascade calls Opus on 48% of dev documents and 67% of held-out documents. It also has the
  highest schema-valid rate of any strategy: 93.3% on dev and 95.0% on held-out, against 90.0% and
  91.7% for Opus alone.

Full tables with review rate, documents fully automated and latency are in
[`evals/results/dev_summary.md`](evals/results/dev_summary.md) and
[`evals/results/heldout_summary.md`](evals/results/heldout_summary.md).

### Savings by scan quality

| Pages | dev cost: Opus only → cascade | Saving | held-out cost: Opus only → cascade | Saving |
|---|---|---|---|---|
| Clean | $0.0100 → $0.0021 | **79%** | $0.0077 → $0.0034 | 56% |
| Light noise | $0.0099 → $0.0052 | 48% | $0.0105 → $0.0089 | 16% |
| Heavy noise | $0.0143 → $0.0149 | −4% | $0.0130 → $0.0134 | −3% |

On heavily degraded pages the rules and Haiku disagree, so nearly every page escalates, and the
escalation is warranted. The saving depends on how much of the workload is clean.

### Findings

1. **A narrow request to the strong model cost more than a full read.** The first design sent Opus
   only the unsettled fields, with the earlier readings and failed checks. That request averaged
   $0.018, against $0.010 for a full-page read whose system prompt is cached. With it, the cascade
   cost 37% *more* than Opus alone on held-out. Switching to the full read cut cost per document
   from $0.0077 to $0.0060 on dev and from $0.0134 to $0.0074 on held-out. Accuracy held or
   improved. ([DECISIONS #9](DECISIONS.md))
2. **Arithmetic shows a row's amounts are right, not the codes beside them.** An experiment that
   accepted Haiku's service-line fields whenever the line charges added up to the total added 12
   silent errors: place of service read from a date, modifiers dropped or invented. With that
   guarded, it saved only 3–5% of Opus calls, so it was not adopted.
   ([DECISIONS #11](DECISIONS.md))
3. **Rules break on new layouts; models generalize.** On the unseen layout the rules read 6% of
   fields correctly, Haiku 98.1%, and the cascade 98.7%.
4. **Most remaining silent errors are values the OCR damaged on the page.** `HERNANDZ` for
   HERNANDEZ is one example. Every tier transcribes them faithfully, and they pass the evidence
   check because the damaged text is what is printed. Catching them needs the page image or
   reference data such as a member roster or vendor master.

## Getting started

**Requirements:** Python 3.11+, [uv](https://docs.astral.sh/uv/), and Anthropic API access for the
model tiers.

```bash
git clone https://github.com/aksh-ay06/claims-document-extraction.git
cd claims-document-extraction
uv sync --extra llm --extra api
```

Authenticate with `ant auth login` (or set `ANTHROPIC_API_KEY`). The rules strategy, the tests and
any replayed evaluation need no credentials.

To run through the [LLM gateway](https://github.com/aksh-ay06/llm-gateway) (failover between
upstreams, caching, a daily budget, a trace and cost record per call), set two variables. No code
change; unset them to call the API directly again.

```bash
ANTHROPIC_BASE_URL=http://localhost:8080     # the gateway
ANTHROPIC_API_KEY=<gateway key for claims-extract>       # for eval runs: the claims-extract-evals key (no cache)
```

Reproduce the published results without an API key:

```bash
uv run extract eval --set dev --strategy cheap strong cascade --mode replay
```

Open the review screen on the held-out set, also from the recordings:

```bash
uv run extract batch --set heldout --strategy cascade --mode replay
uv run extract serve            # http://127.0.0.1:8010
```

Or run it in Docker:

```bash
docker build -t claims-extract .
docker run --rm -p 127.0.0.1:8010:8010 -e ANTHROPIC_API_KEY claims-extract
```

## Usage

| Command | Purpose |
|---|---|
| `extract data generate --set NAME` | Generate a labelled synthetic set (text, PNG, `labels.jsonl`) |
| `extract run PAGE.txt --type claim` | Extract one document and print each field with its status |
| `extract eval --set NAME --strategy S [S ...]` | Score strategies; `--all` for every strategy, `--limit N` for a sample |
| `extract report --set NAME` | Latest saved result per strategy, as one table |
| `extract batch --set NAME` | Extract a set into the review queue |
| `extract corrections` | Reviewer corrections by field and by tier |
| `extract serve` | Start the review screen and HTTP API |

**Strategies**

| Strategy | Behaviour |
|---|---|
| `rules` | Tier 0 only |
| `cheap` | Haiku 5.5 only |
| `strong` | Opus 5.5 only |
| `cascade` | Rules → Haiku → Opus → review *(recommended)* |
| `cascade-lenient` | Also accepts an Opus reading at MEDIUM without a second source |
| `cascade-rows` | Experiment: accepts Haiku's service-line fields that arithmetic checks back up (not adopted) |
| `cascade-resolve` | The first design: Opus receives only the unsettled fields (kept for comparison) |

**Recording modes (`--mode`)**

| Mode | Behaviour |
|---|---|
| `live` | Always call the API |
| `record` | Call the API and store each response |
| `replay` | Use recordings only; fail on any request not recorded |
| `auto` | Replay where possible, call and record the rest *(default)* |

Recordings are keyed by a hash of model, effort, prompt version, prompts and output schema.
Changing a prompt therefore invalidates its recordings instead of silently replaying stale
answers.

## Review workflow and API

The review queue lists documents with unsettled fields. Each document page shows:

- the page image;
- the flagged fields first, each with the reason it was flagged and every tier's reading as a
  one-click option;
- the automatically accepted fields, collapsed but still editable.

Saving a review:

1. normalizes and validates each value, and rejects anything unparseable;
2. logs every change, with which tier produced the replaced value and whether that value had been
   accepted automatically, so silent errors found in review are counted separately;
3. writes the document's final values to `evals/corrections.jsonl`. Run
   `extract eval --set corrections` to score any strategy on reviewed documents.

| Endpoint | Description |
|---|---|
| `POST /api/extract` | Body `{doc_type, text, strategy?, doc_id?}`; returns the extraction and adds it to the queue |
| `GET /api/docs/{id}` | A stored extraction with per-field status, confidence and candidates |
| `GET /healthz` | Health check |

## Project structure

```
src/claims_extract/
  generate.py      synthetic documents, labels and page images
  normalize.py     canonical forms per field kind (dates, money, codes, names, reference numbers)
  schemas.py       field definitions, Pydantic output models, model answer schemas
  rules.py         tier 0: label-anchored extraction per layout
  llm.py           tiers 1-2: Anthropic calls, cost accounting, recordings, call log
  validators.py    format checks and cross-field checks
  verify.py        on-page evidence and confidence levels
  cascade.py       strategies and routing
  store.py         review queue (SQLite) and corrections
  api.py           review screen and HTTP API (FastAPI)
  evals.py         scoring, breakdowns and reports
prompts/           versioned system prompts
data/              generated dev and held-out sets
evals/cassettes/   recorded model responses
evals/results/     saved evaluation runs and summary tables
tests/             unit and integration tests (pytest)
```

GitHub Actions runs the test suite on Python 3.11 and 3.12. It then runs the rules evaluation, and
replays the model evaluation from `evals/cassettes/`.

## Design decisions

[DECISIONS.md](DECISIONS.md) records the reasoning behind each choice, including two that were
tried and changed after measurement. The key ones:

- Confidence from verifiable checks rather than model self-assessment (#1).
- Escalate cheapest first; settled fields are never overwritten by a later tier (#2).
- A row's own arithmetic does not vouch for it unless the rows also reconcile to the subtotal (#3).
- Printed totals that don't add up are flagged, never corrected (#4).
- Synthetic data with a held-out unseen layout, to test generalization honestly (#5).
- Escalation uses a full read, because a narrow request cost more (#9).
- OCR swaps in reference numbers are fixed only where the shape leaves no doubt (#10).

## Limitations

- **Synthetic documents.** Real scans vary more, and real OCR errors are not uniformly random.
- **Text input only.** There is no OCR stage and no page images are sent to the models. Values
  damaged by OCR can be flagged by cross-checks but not recovered.
- **Single-page documents** and a single reviewer. The review screen has no authentication and
  should be bound to localhost.
- **Sample code lists.** Format checks validate the shape of HCPCS and ICD-10-CM codes, not
  membership in the full code sets.

## License

[MIT](LICENSE)
