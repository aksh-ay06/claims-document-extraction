# Decisions

Short records of choices that shaped the project, newest last.

## 1. Confidence comes from checks, not from the model

Models are poor judges of their own mistakes, and a self-reported score can't be audited. Each field
instead gets a level from things the code can verify:

- **format**: NPI check digit (Luhn with the 80840 prefix), EIN, ICD-10-CM and HCPCS shapes, member-ID
  patterns per payer, place-of-service codes;
- **evidence**: the value is printed on the page, allowing for OCR swaps (O/0, l/1, S/5, B/8) and
  separators;
- **arithmetic**: line charges sum to the claim total; line amounts to the subtotal; subtotal + tax to
  the total;
- **agreement**: two independent readers (rules, Haiku, Opus) give the same value.

A field is accepted at HIGH (format + evidence + a strong arithmetic check), or at MEDIUM when two
sources agree. Everything else goes up a tier, and after the last tier to a person.

## 2. Three tiers, cheapest first

Rules run first and cost nothing. Haiku 5.5 reads the whole page. Opus 5.5 is called only when a
field is still open after that. Fields already settled keep their value whatever Opus reads. (The
first version sent Opus only the open fields; see #9.)

## 3. A row's own arithmetic doesn't vouch for it

The first oracle run found silent errors where `quantity x unit price = amount` passed on a row read
from the wrong line, and trivially on every quantity-1 row. Row math now counts as a strong check only
when the quantity is above 1 *and* the rows add up to the subtotal.

## 4. A printed total that doesn't add up is kept, and flagged

The label is what is printed. Correcting it silently would hide a billing error from the person who
should see it, so the prompts say never to fix totals, and the failing arithmetic check sends the field
to review.

## 5. Synthetic data, with an unseen layout held out

There is no public set of labelled claim forms. The generator makes CMS-1500-style claims and DME
invoices in three layouts with three OCR noise levels and known traps (a referring-provider NPI next
to the billing NPI, totals that don't add up). The held-out set adds a fourth, narrative layout the
rules were never written for, so the eval shows what happens when a new form arrives. All people,
payers and providers are fictional; codes are real HCPCS Level II and ICD-10-CM.

## 6. No OCR, no images to the models (v1)

The input is OCR text. Page images exist for the reviewer only. Sending images would test a different
thing (vision OCR) and multiply cost; it's a candidate for v2.

## 7. Recorded responses for repeatable evals

Model responses are stored in `evals/cassettes/<set>.jsonl`, keyed by a hash of model, effort, prompt
version, prompts and schema. `--mode replay` re-runs an eval with no API key and fails on any request
that was never recorded, so CI and readers get the same numbers as the original run. Changing a prompt
changes the key, so a stale recording can't be replayed by accident.

## 8. Reviewer corrections become eval data

Saving a review writes the document's final values to `evals/corrections.jsonl` (replacing an earlier
label for the same document) and logs every changed field, with which tier's value was changed and
whether it had been accepted automatically. `extract eval --set corrections` scores any strategy on
those documents, and the corrections page shows which fields and tiers fail most.

## 9. Escalate with a full read, not a targeted request

The first design sent Opus only the open fields, with the earlier readings and the failed checks,
expecting a small request. The live run (13 December 2026) showed the opposite:

| Opus call | Mean cost | Uncached input tokens | Output tokens |
|---|---|---|---|
| targeted (`resolve-v1`) | $0.018 | 1,422 | 594 |
| full read (`extract-v1`) | $0.010 | 326 | 415 |

The page, the candidates and the checks sit after the cache breakpoint, while the full read only
adds the page to a cached system prompt.

On held-out, the cascade was therefore 37% dearer than Opus alone. The cascade now escalates with
the same full read the `strong` strategy uses, and only Opus's readings of open fields count.
Re-scored from the recordings with no API calls:

- dev: $0.0077 → $0.0060 per document;
- held-out: $0.0134 → $0.0074;
- accuracy equal or better on both.

The targeted design is kept as `cascade-resolve` for comparison.

## 10. Fix OCR swaps in reference numbers only where the shape is unambiguous

Invoice, account and group numbers are a letter prefix, a dash and a run of digits. When the
digit part is four or more characters and one character is a letter that OCR confuses with a digit
(two, when the part is five or more), it is read as that digit: `ACCT-GO530` becomes `ACCT-60530`.
The same goes for one digit in the prefix (`1NV-` becomes `INV-`). Anything else stays as printed. A
dropped character (`IV-26686`) can't be repaired from the text.

## 11. Tried and not adopted: accept service lines vouched for by the total

After #9 the cascade still called Opus on 48% of dev documents and 67% of held-out ones. Most of
the open fields were service-line fields that only Haiku had read. The idea: when the document's
total check passes (every row's charge adds up to the printed total), each row was read in the
right place. So accept Haiku's verified MEDIUM readings of that row's other fields (code, place of
service, units and so on) on their own. Kept as the `cascade-rows` strategy and scored from the
recordings, with no API calls.

| Version | dev Opus calls / doc | dev silent errors | held-out Opus calls / doc | held-out silent errors |
|---|---|---|---|---|
| cascade | 0.48 | 1.1% | 0.67 | 0.7% |
| rows, as first written | 0.38 | 1.4% | 0.58 | 1.1% |
| rows, no overruling the rules | 0.45 | 1.2% | 0.65 | 0.8% |

The first version let Haiku overrule rules readings that disagreed with it: place of service taken
from a date (`01` for `12`), modifiers dropped or invented. Haiku was wrong each time, and twelve
new silent errors appeared. With disagreements sent to Opus again, the saving almost vanished: a
correct total shows the charges are right, not the codes beside them.

The cascade stays as it is. What remains is how much of the workload is noisy (the cut by noise
level is in the README).
