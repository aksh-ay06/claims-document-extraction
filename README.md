# Claims document extraction with a review loop

Turns OCR'd claim forms (CMS-1500 style) and supplier invoices into validated JSON. Each field passes
through three tiers, cheapest first:

1. **Rules**: regexes anchored on the form's labels.
2. **Claude Haiku 5.5**: reads the whole page.
3. **Claude Opus 5.5**: called only when a field is still in doubt.

Fields no tier can settle go to a person, and every review is added to the eval set.

Part of an insurance-operations portfolio, alongside
[coverage-policy-assistant](https://github.com/aksh-ay06/coverage-policy-assistant) and
[claims-triage-agent](https://github.com/aksh-ay06/claims-triage-agent).

## How a field is settled

```
OCR text ─► rules ──► checks ──► accepted?
                │                  │ no
                ▼                  ▼
             Haiku (whole page) ─► checks + agreement with rules ──► accepted?
                                                                       │ no
                                                                       ▼
             Opus (reads the page; only its readings of the open fields count)
                                                                       │
                                     still not settled ───────────────► review queue
```

Confidence never comes from the model's own opinion. It comes from checks the code can verify
([DECISIONS.md](DECISIONS.md) #1):

| Check | Examples |
|---|---|
| Format | NPI check digit, EIN, ICD-10-CM / HCPCS shape, payer member-ID pattern, place-of-service code |
| On the page | the value is printed in the text, allowing for OCR swaps such as O/0 and l/1 |
| Arithmetic | line charges = total charge; line amounts = subtotal; subtotal + tax = total |
| Agreement | two tiers read the same value |

Output is validated against Pydantic models (`Claim`, `Invoice`); schema validity is reported per run.

## Results

The data is synthetic and seeded (no public labelled claim forms exist; see DECISIONS #5):

- **dev**: 60 documents in the three known layouts.
- **held-out**: 60 documents, about a quarter in a narrative layout the rules were never written for.
- Both sets mix clean, light and heavy OCR noise.

Live run on 13 December 2026, Haiku 5.5 at low effort, Opus 5.5 at medium effort. Total spend
across both sets and all strategies was $2.34. The responses are recorded in `evals/cassettes/`,
so `--mode replay` reproduces these tables for free.

Tables are re-scored from those recordings after two changes (DECISIONS #9, #10): escalation now
uses a full Opus read, and reference numbers get an OCR fix. The re-score made no API calls.

**dev** (60 documents, known layouts):

| Strategy | Field accuracy | Silent errors | Fields to review | Schema valid | Cost / doc | Opus calls / doc |
|---|---|---|---|---|---|---|
| rules | 85.9% | 4.9% | 12.9% | 71.7% | $0 | 0 |
| cheap (Haiku) | 97.0% | 1.6% | 3.7% | 86.7% | $0.0004 | 0 |
| strong (Opus) | 98.4% | 0.8% | 2.6% | 90.0% | $0.0109 | 1.00 |
| **cascade** | **98.0%** | **1.1%** | **2.6%** | **93.3%** | **$0.0060** | **0.48** |
| cascade-resolve (first design) | 97.9% | 1.2% | 2.7% | 93.3% | $0.0077 | 0.48 |

**held-out** (60 documents, 17 in an unseen layout):

| Strategy | Field accuracy | Silent errors | Fields to review | Schema valid | Cost / doc | Opus calls / doc |
|---|---|---|---|---|---|---|
| rules | 64.2% | 4.3% | 36.3% | 45.0% | $0 | 0 |
| cheap (Haiku) | 97.4% | 1.2% | 5.4% | 86.7% | $0.0003 | 0 |
| strong (Opus) | 98.4% | 0.8% | 4.2% | 91.7% | $0.0098 | 1.00 |
| **cascade** | **98.4%** | **0.7%** | **4.3%** | **95.0%** | **$0.0074** | **0.67** |
| cascade-resolve (first design) | 98.1% | 0.9% | 5.7% | 95.0% | $0.0134 | 0.67 |

*Silent errors* are wrong values accepted without review: the number that matters, since a flagged
error costs a reviewer a minute and an accepted one pays a claim wrong. `cascade-lenient` scored
within 0.2 points of `cascade` at the same cost. The `cascade-resolve` rows are from the original
run, before the reference-number fix.

What the runs showed:

- **The cascade matches Opus on accuracy and is cheaper, but not yet by 70%.**
  - dev: 45% cheaper.
  - held-out: 24% cheaper.
  - Both reach the highest schema-valid rate of any strategy, because cross-field arithmetic
    catches values that individual reads get wrong.
- **The first escalation design cost more than Opus alone on held-out.** It sent Opus only the open
  fields, with the earlier readings and failed checks. That request averaged $0.018, against $0.010
  for a full read whose system prompt is cached.
- **The saving depends on scan quality.** Both tiers are perfect on clean pages, and the cascade
  costs much less there. On heavily noised pages it saves almost nothing, because noise breaks the
  rules and Haiku and the rules disagree, so nearly every such page escalates.

  | Pages | dev: Opus / cascade per doc | Cut | held-out: Opus / cascade per doc | Cut |
  |---|---|---|---|---|
  | clean | $0.0100 / $0.0021 | 79% | $0.0077 / $0.0034 | 56% |
  | light noise | $0.0099 / $0.0052 | 48% | $0.0105 / $0.0089 | 16% |
  | heavy noise | $0.0143 / $0.0149 | −4% | $0.0130 / $0.0134 | −3% |

  On a workload of mostly clean scans in known layouts, the 70% figure is within reach. On this mix
  (a fifth heavy noise, a quarter unseen layout in held-out) it isn't.
- **Accepting Haiku's service lines on arithmetic alone didn't help** (`cascade-rows`,
  DECISIONS #11). Done safely, it removed 3–5% of Opus calls. The remaining escalations are real:
  rules and Haiku disagreeing on noisy rows, and header fields only Haiku read on the unseen layout.
- **Rules fail on new layouts; the models don't.** On the unseen layout the rules read 6% of
  fields, Haiku 98%, the cascade 99%.
- **Most remaining silent errors are values the OCR noise damaged on the page** (`HERNANDZ`,
  `IV-447776`). Every tier copies them, and they pass the on-page check because the damaged text
  is what is printed. Catching them needs the page image or a reference list (member roster,
  vendor master). Text-only checks can't.

## Quickstart

```
uv sync --extra llm --extra api
ant auth login            # or set ANTHROPIC_API_KEY

extract data generate --set dev                                 # already committed under data/
extract eval --set dev --strategy rules --mode live            # free
extract eval --set dev --all                                    # calls Claude, records responses
extract eval --set dev --all --mode replay                      # re-run from recordings, no key
extract batch --set dev --strategy cascade                      # fill the review queue
extract serve                                                    # http://127.0.0.1:8010
extract run path/to/page.txt --type claim                       # one document
uv run pytest -q
```

Strategies:

- `rules`, `cheap` (Haiku only), `strong` (Opus only);
- `cascade`;
- `cascade-lenient`: the cascade, but it also accepts Opus at MEDIUM without a second source;
- `cascade-rows`: the cascade, also accepting Haiku's service-line fields when the total check
  vouches for the row (an experiment, not adopted);
- `cascade-resolve`: the first design, where Opus gets only the open fields.

Recording modes (`--mode`):

- `live`: always call the API.
- `record`: call the API and store the responses.
- `replay`: recordings only; fail on anything missing.
- `auto`: replay what exists, call and record the rest (the default).

## Review screen

`extract serve` opens the queue of documents with flagged fields. A document page shows:

- the page image on the left;
- the flagged fields on the right, each with why it was flagged and every tier's reading as a
  one-click option;
- the accepted fields, collapsed below them, still editable.

Saving a review does two things:

- logs each changed field, with which tier produced the old value and whether it had been accepted
  automatically (`/corrections` and `extract corrections` summarise these);
- writes the document's final values to `evals/corrections.jsonl`, so that
  `extract eval --set corrections` scores any strategy on reviewed documents.

The HTTP API:

| Method and path | What it does |
|---|---|
| `POST /api/extract` | Takes `{doc_type, text, strategy}`, returns the extraction and queues it |
| `GET /api/docs/{id}` | Returns a stored extraction |
| `GET /healthz` | Health check |

## Layout

```
src/claims_extract/
  generate.py    synthetic documents, labels, page images
  normalize.py   canonical forms per field kind (dates, money, codes, names)
  schemas.py     field maps, Pydantic output models, model answer schemas
  rules.py       tier 0
  llm.py         tiers 1 and 2: Anthropic calls, cost, recordings, call log
  validators.py  format and cross-field checks
  verify.py      evidence on the page, confidence levels
  cascade.py     strategies and routing
  store.py       review queue (SQLite) and corrections
  api.py         review screen and API
  evals.py       scoring and reports
prompts/         versioned system prompts (extract-v1; resolve-v1 for cascade-resolve)
data/dev, data/heldout   generated sets: text, PNG, labels.jsonl
evals/results    saved eval runs
```

## Limits

- Synthetic forms: real scans vary more, and real OCR errors aren't uniformly random.
- Single-page documents. Text in, no OCR, no images sent to the models.
- One reviewer at a time; no authentication on the review screen. Bind to localhost.
- The HCPCS and ICD-10 lists are samples, so the format checks test shape, not membership in the full
  code sets.

MIT licence.
