# Translation engineering upgrade — v0.16.0 local candidate

The Phase 19 upgrade has passed its scoped Windows/Linux engineering checks and
eight small Free/OpenRouter translation paths. It is a local candidate, not a
published release. Other providers and macOS are not newly certified by this work.

## Review workflow improvements

Open Review → Subtitle-only review to use bulk correction. Choose a literal
find/replacement and scope (visible filtered cues, selected cues, or all cues),
preview the changes, then Apply preview. Preview pages contain at most 100 rows.
Undo reverses the last bulk draft operation only when intervening edits have not
changed it; otherwise regenerate a preview rather than discard newer edits.
Save reviewed copy writes a separate subtitle. Formatting and timing are protected
by bulk correction. The original file is not overwritten.

Attach an existing SubNyx translation memory, enter its exact source/target language
codes and a cue ID, then Find memory suggestions. This read-only comparison
returns up to three similar approved entries from the latest 5000 eligible
entries. Similarity is not a confidence score for correctness. Numbers, negation,
names, context and gender still need human checking. Copy does not apply a
suggestion, approve it, or promote it into automatic exact reuse.

During a GUI translation, Live draft shows the latest 20 cues after each batch
passes structural validation. It is not token-by-token streaming or final QA.
The ephemeral preview clears on success, failure or stop and is never stored in
logs/history. Closing the browser does not cancel the translation. Final output
may differ after review/QA. See AGENT_INTEGRATION.md for the separate machine
review-edit and memory-suggest interfaces; the terminal menu remains simple.

## Available changes

- A well-formed provider response with explicit IDs can retain individually
  validated cues while only missing or invalid cues are repaired. Unknown IDs,
  conflicting duplicates and ambiguous positional responses are not trusted.
- Exact translation memory preserves case: `US` does not match `us`. Approved
  legacy entries are checked against their original source before reuse. New
  entries use a separate identity namespace; old databases are not destructively
  migrated. Fuzzy suggestions are not implemented by this change.
- **Packed batching** is available under Advanced → Batching mode, in Settings,
  and via `--batch-mode packed`. It fills bounded cue batches and prefers pauses
  near a size limit. It separates gaps of at least 10 seconds or four times the
  selected pause sensitivity. These are scheduling hints, not scene detection.
  Existing Scene-aware and Fixed modes remain available and unchanged.
- The usage panel includes a batch-plan preview. Prompt-aware token estimates
  account for serialized instructions and supplied context instead of a fixed
  small overhead. Estimates are not provider billing measurements or guaranteed
  context-window limits. Oversized single cues are reported and kept intact.
- Compatible API requests can learn explicit temperature or token-parameter
  rejections for the endpoint/model during a run. Corrections are bounded;
  authentication failures do not trigger negotiation, and no model is switched.
- **Whole-request token limit** in Expert controls, or
  `--request-token-limit 4096`, enables a local estimated ceiling. It includes
  the serialized prompt, twice the cue-payload estimate as an output allowance
  (minimum 256), and a 10% safety margin. `0` disables it. Oversized batches split
  before dispatch; a single cue that cannot fit stops without truncation. This
  is a heuristic guard, not an exact model tokenizer or a monetary spending cap.

- **Rolling scene summaries** (Expert / `--rolling-summary`) requests a short
  source-grounded summary in each translation response, not a separate AI call.
  Requires Smart or Full context and serial batches. Retains at most three
  summaries of 600 UTF-8 bytes each within the existing context budget. They
  remain unverified hints, never approved evidence of identity or gender.
- **Batch term proposals** (Expert / `--term-proposals`) requests up to eight
  suggestions per batch and retains at most 200 per subtitle. Terms must appear
  in the source; suggestions are never automatically applied. Review shows both
  source and suggested translation. Approve/reject there, then select that
  `.glossary.json` file for a later translation; only approved mappings are used.
  Both metadata options add output tokens and use one worker. Supported backends:
  OpenRouter, OpenAI-compatible APIs, Gemini and Ollama. Other routes (including
  Free and agent-assisted) reject these opt-ins instead of silently ignoring
  them. Cross-provider fallbacks must be disabled for metadata-enabled runs.
- **Independent semantic reviewer** (Expert / `--review-provider`,
  `--review-model`) uses its own configured provider/model without modifying
  the main translator. The model list is discoverable in pages of ten. Separate
  reviewer consent (`--reviewer-consent`) is required, and its destination is
  included in the privacy receipt. Explicit review routing disables SubNyx's
  cross-provider and Gemini model fallbacks. Selecting a reviewer does not
  enable semantic review: Refined quality or Smart gender checking must request
  it. OpenRouter's own configured upstream routing still applies.
- **Review cue-pass budget** (`--review-max-cues`) limits optional semantic
  review passes per subtitle, including strict second passes. `0` retains the
  previous unlimited behaviour. Budget exhaustion or invalid review responses
  preserve the validated draft. Compatible checkpoint resumes retain reserved
  passes, including a pass interrupted after reservation. This is not a token,
  transport-retry, style-alignment or structural-repair cap. Changing review
  provider/model/configuration invalidates incompatible checkpoints.
- Windows diagnostic log handlers now release file handles between events and
  defer rotation if another process briefly holds the file. A write failure
  sets diagnostic-health state rather than printing a raw logging traceback
  into an agent CLI response. Rotation limits are best effort under contention.

## Release status

Fuzzy suggestions, safe bulk correction, validated-batch draft preview and the
scoped combined certification were completed in v0.16.0. Public release remains
pending. See the newer review-assistance plan for work after this baseline.
