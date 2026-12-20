# Real-corrections benchmark (`nyx-translator benchmark`)

A permanent, cue-level regression benchmark built from translations that were
already paid for and reviewed. Use it to measure a prompt, model, reviewer or
QA change without re-translating whole episodes. Paid evaluation costs depend
on the model, route and input length.

**The data is private.** The command ships with Nyx; the items never do. Keep
the benchmark folder outside the repository and outside any distributable.

## Item format (`nyx-benchmark-item/1`)

One JSON object per line in `items.jsonl`:

| Field | Meaning |
|---|---|
| `item_id` | `source_set:episode:cue`, stable across imports |
| `source`, `speaker` | English cue and the speaker label when the evidence has one |
| `neighbors_before`, `neighbors_after` | previous/next English cue (context only) |
| `nyx_output` | the Arabic Nyx actually delivered |
| `label` | `corrected` (an accepted correction exists), `flagged` (a confirmed error without a reference) or `control` (reviewed and kept) |
| `reference` | the accepted correction (`corrected` only) |
| `severity` | the recorded class where one exists (Phase 21: critical, substantive, optional, layout-only, disputed, material, minor…); `unclassified` otherwise |
| `failure_type`, `failure_type_basis` | name, addressee, gender, number, role, omission, meaning, grammar, style, layout or unknown — a **keyword heuristic over the recorded reason**, marked as such |
| `provenance` | evidence file (relative), its SHA-256 and the record key |
| `split` | `dev` or `heldout`, fixed by a hash of `item_id` |

## Sources

| Name | Evidence | Items |
|---|---|---|
| `dexter` | Dexter: Resurrection S02E01–05, Phase 21 R0: every accepted edit (with the Phase 21 severity) and the 250 blind-audited untouched cues | 762 corrected + 250 controls |
| `phase21` | Phase 21 qualification (Frieren, Spy × Family): source-verified findings on delivered cues, with speaker and neighbours from the sent request | 34 |
| `odyssey` | *The Odyssey* (2026) full review: every final edit and as many unchanged cues | 227 + 227 |
| `dbs`, `dbk` | Dragon Ball Super / Kai: cues whose published text differs from the Nyx draft (reason from the adjudication record when present), and unchanged cues; seeded sample capped per series | ≤ 400 + as many controls |

Accepted edits include stylistic preferences; an edit is not automatically an
error. Report results by severity and failure type, not as one error rate.

## Commands

```text
nyx-translator benchmark import  --evidence-root <nyx checkout> --out <private folder>
nyx-translator benchmark verify  --data <private folder>        # re-import, compare every hash; no writes
nyx-translator benchmark stats   --data <private folder>
nyx-translator benchmark seed-phase21 --data <folder> --evidence-root <checkout>   # free: stored Phase 21 judgements
nyx-translator benchmark phase21-check --evidence-root <checkout>                  # recompute recorded Phase 21 profiles
nyx-translator benchmark score --data <folder> --arm NAME [--candidates FILE.json] [--split dev|heldout|all]
                               [--source-set NAME] [--limit N] [--judge-model MODEL] [--max-usd 0.05]
nyx-translator benchmark calibrate --data <folder> [--judge-model MODEL] [--max-usd 0.05]
nyx-translator benchmark label-cases --data <folder> [--model MODEL] [--cross-check MODEL] [--max-usd 0.05]
nyx-translator benchmark cases --data <folder> [--arm NAME] [--candidates FILE.json]
```

Run `verify` before comparing results. It reimports evidence locally and checks
the exact stored bytes, dataset and split hashes, counts, source files and item
provenance. A mismatch or unreadable manifest returns a nonzero exit code.

Omit `--candidates` to evaluate stored output. With a JSON file, both `score`
and `cases` distinguish changed text (`translated`), exact stored text
(`unchanged`), blank strings (`failed`) and absent IDs (`missing`). Only
the first two enter candidate checks and scoring. **For older sparse files**,
include the stored text explicitly for each cue intentionally left unchanged.
An empty object now selects no candidates.

`--limit` samples the same items across arms for a given split, source selection
and dataset. Zero selects no items. Compare `cohort_sha256`, coverage and
scored counts before comparing rates. Equal cohorts can have different gaps.

## Scoring

The judge sees the English cue, its speaker if available, at most one neighbour
on each side and two anonymized Arabic candidates in random order — the arm's text and the stored
Nyx output. Ordinary scoring adds no reference. Calibration deliberately uses
accepted corrections as blind candidates. Case labelling and its optional
cross-check use the correction where available, otherwise the stored output.
Only authorize paid evaluation of text you have permission to send.
Grades follow the Phase 21 rubric (C critical, S substantive, P polish, G good,
U insufficient evidence). Reports give, per split:

* **failure set** (`corrected` + `flagged`): critical/substantive count,
  `fixed` (stored S/C → arm P/G) and `made_worse`;
* **controls**: `rewritten` and **harmful rewrites** (arm S/C where the stored
  output was P/G);
* counts by failure type, tokens, requests and spend.

New judgements in `judgements.jsonl` record the dataset hash and bind the
rubric, model, cue, speaker, immediate neighbours and both candidates.
Matching older and seeded Phase 21 records remain reusable for free. Reports
count those hits under `legacy_context_unverified`. Their original context
cannot be confirmed. Both caches skip and count corrupt lines and incomplete
tails without rewriting old entries. Missing or ambiguous replies stay unscored.

### Paid requests

The default `--max-usd 0` uses cached evidence only and makes no network
requests. A positive finite amount enables new OpenRouter requests. Nyx
checks route pricing once per needed model and shares one invocation budget
across batches, including the optional second labeller. Before each request it
reserves a conservative charge within the remaining budget and a $1 request
ceiling. It pins the route and price limits, disables fallback and automatic
retries, and requires both output token limits and JSON response support.
Nyx requests temperature zero and low reasoning effort independently, only
when the selected route advertises each parameter.

If the judge gives different grades to identical texts, Nyx leaves that pair
unscored and uncached. A later paid run can request it again and incur another
charge. A cache-only run leaves it unscored and sends nothing.

`spend.usd` counts reported charges including zero. `spend.reserved_usd`
shows the amount still held for unknown charges. A route without a verifiable
bound, an uncertain delivery or a reported overrun stops the command with
a nonzero exit. Check provider billing before retrying. Each new invocation
has its own budget. These bounds depend on the provider honoring its prices
and token limits.

**Known limitation (Phase 23 Gate 5):** the default `openai/gpt-4o-mini` judge
grades about a third to a half of accepted corrections as substantive errors.
Treat a single cheap judge as a screening signal; calibrate the judge on the
`reference` arm before trusting a comparison.

Use the development half for tuning and the held-out half only to confirm.
