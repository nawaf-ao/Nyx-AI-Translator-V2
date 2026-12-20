# Provider status and credentials

Embedded source selection, decoding, candidate previews and subtitle preflight run locally. Choosing an encoding does not certify a provider. A `source-track-mismatch` calls for checking the source language or selecting the intended track. Local container tests provide no additional provider certification.

SRT player compatibility, opening credit alignment in multilingual QA, saved review warnings and local recognition of previously published subtitles are checked offline. These checks make no provider requests and leave provider certification unchanged.

For prompt-capable routes and agent guidance, the optional `dialogue_turns` count describes dash-led turns. Wrapped continuations and ASS hard spaces do not add turns. This correction was checked with simulated replies and adds no provider certification.

Local script checks, mixed-source detection, readability selection and linked review decisions were checked with synthetic replies only. Provider certification is unchanged. Explicit `ar-Latn` retains the Latin-script prompt on supported routes. Provider support for individual tags varies. A changed Auto source lock can require new billed work in a separate checkpoint. Refined and Best can make more or fewer requests depending on readability settings and layout. A copied-fragment advisory adds no requests.

## Reply validation and recovery

Multi-cue model replies must identify their cues. Positional translation services must return the requested count and text fields. A complete valid answer can be accepted even when the provider signals a length limit. If the model reaches its output limit before writing any text, check the output token limit and reasoning settings before retrying. The machine error category remains `malformed-response` for compatibility. An incomplete mapping can cost additional requests for missing or invalid cues.

English-to-Arabic speaker-name guesses are local review notes. They add no provider calls. Other checks can still select the same cue. Offline replay and simulated responses cover this change. Live provider certification is unchanged.

Nyx honors individual rate-limit delays up to ten minutes. Longer delays stop the run. Check provider usage before resuming. Local rewrite checks make no requests. Existing targeted repairs and optional review passes can be billed. These checks use simulated replies and do not change provider certification.

### Provider failures and usage

Nyx reduces a batch on an explicit size rejection. An outage or a generic HTTP 400 stops after eligible transport attempts without splitting the dialogue. Translation GET requests and ordinary generation requests allow up to two transport retries for eligible temporary failures. OpenRouter’s upstream HTTP 400 (`Provider returned error`) can retry twice without splitting. A specific context-length rejection reduces the batch immediately. Error details show bounded identifiers and omit upstream messages. Discovery and pricing checks make one attempt per request. Paid full review still makes one attempt and keeps uncertain deliveries blocked for manual inspection.

On the combined Free route, Google throttling or exhausted temporary failures may lead to MyMemory for the rest of that batch only when the source language is locked. With an unresolved source Nyx reports the failure. DeepL reports quota exhaustion separately. Gemini can discover a replacement for a missing model after a real HTTP 404 when model substitution is enabled. This leaves your saved selection intact. Recovery is per file and target. A second target can incur another failed request and discovery. Discovery fetches up to ten pages of 1,000 models, removes duplicates and stops with an incomplete-list error if a page token repeats or exceeds the bound.

For filtered replies, Nyx keeps independently validated cues. A fully blocked request can use an explicitly configured backup. When authorized routes still return a block, Nyx can make up to six additional isolation requests per file and target, including transport retries. Unresolved cues keep their source for review. Two wholly blocked batches stop further scheduling after the current wave. Check saved progress before resuming. A fresh invocation has a fresh recovery allowance.

In usage reports, `request_count` counts logical requests and `retry_count` counts additional transport attempts actually started. Their sum is `network_attempt_count`. Model discovery is separate. A parameter correction starts a new logical request. `missing_usage_requests` counts requests with no usable metrics and is unknown for older saved usage. Metrics listed in `incomplete_metrics` are reported subtotals. The provider may bill work for which Nyx received no usage.

### Glossary selection

Nyx selects approved terms locally for the active language pair. Prompt-capable routes can receive relevant renderings within the existing context limits. Project audits and glossary transfers are local. Offline request capture covers selection and does not change live provider qualification.

### DeepL and estimates

DeepL sends up to 50 consecutive texts with identical native context in one form, up to 128 KiB after encoding. Nearby sends adjacent source dialogue and can prevent grouping. Nyx runs grouped ASS boundary checks before sending the full texts. A failed boundary check therefore leaves no full group to resend. Other repairs depend on the reply. With Nearby and an explicit backup, Nyx keeps the scheduler batch together for checkpointing and sends only outstanding cues to the backup in a batch. Otherwise compatible checkpoints retain each completed DeepL group. Unsaved work, including a successful boundary check before a failed translation, may be billed again.

In Provider Center, use `https://api-free.deepl.com/v2/translate` for Free (the default) or `https://api.deepl.com/v2/translate` for Pro. Verify the destination before confirming use of an existing key. Nyx never switches the host automatically. No native glossary is submitted to DeepL, Google Cloud or Azure.

Estimates use local heuristics for messages and schemas. The request total includes the selected glossary call and review allowances once. Actual review, history, output length, retries, marker repairs and backups can change usage. The runtime comparison uses a fixed token rule and counts first-pass translation requests. Its observed window includes repairs and selective review, with transport retries separate. It excludes the earlier glossary and later full review.

For a fee estimate, enter both current token prices. Explicit zero rates and known fee-free routes can yield zero. Loopback HTTP services may forward requests to paid models. Missing rates, separate billing, character-based services and pending extraction can leave a fee unknown. A dormant reviewer does not invalidate a single-route price. Arabic Smart Check may still use a reviewer in Balanced mode. Observed summaries show No fee for evidenced free routes, including in-process Argos. A model gets a Free label only with zero input and output rates and no other advertised charge. Discovery prices are not an invoice.

## Interrupted requests

If the connection fails while Nyx waits for a reply to a translation POST or reads a successful reply, Nyx reports `delivery-uncertain`. The provider may have billed the request. Nyx does not automatically resend it or forward it to a backup. Check the provider's usage records before deciding whether to retry manually. Completed batches remain in saved progress. A manual retry can repeat successful DeepL groups within an unfinished batch. Connection setup errors, failures while writing the request and explicit rate-limit rejections have separate retry rules. A network error during a write can be indistinguishable from a connection failure, so delivery cannot always be confirmed.

Recovery checks local records without contacting a provider. Before retrying, check provider usage for requests that may have completed before Nyx recorded the result. A missing optional report alone is no reason to translate a saved subtitle again. Offline recovery tests do not certify a provider or guarantee a refund.

## Local qualification boundary

The offline receipt classifies each enabled destination, including network
servers selected under local providers, connected agents, backup routes and
additional review. A configured key authenticates service requests. The
receipt contains counts and categories and omits keys and dialogue.
Approval of OCR downloads is separate from translation routing. Only OCR
inputs include the download permission in their prepared receipts. A direct
CLI provider self-test reports `not-ready` and exits 3 when configuration
prevents a transaction. This result supplies no provider certification.

The following OpenRouter checks used `openai/gpt-6-luna`. The Phase 21 qualification record dated 2026-12-03 lists four passing ten-cue cases covering external and embedded SRT and ASS. On 2026-12-16 the Phase 31c qualification ran one ten-cue English-to-Arabic SRT. AI glossary, translation and Best review each returned HTTP 200 with provider fallbacks disabled. The subsequent usage-reporting correction was verified offline.

**2026-12-17 · v0.20.0 qualification.** The CLI used OpenRouter `openai/gpt-6-luna` for three English-to-Arabic runs on the same synthetic ten-cue SRT. Reported costs are rounded.

| Run | Requests | Reported cost |
|---|---:|---:|
| Balanced | 1 | $0.0008 |
| Fast | 1 | $0.0004 |
| Balanced after restart | 2 | $0.0004 |

With `--batch-tokens 100`, Nyx planned three batches. The run stopped after the first four cues were checkpointed. The restart reused those four translations and requested only the remaining five cues and then the last cue. The restart cost excludes the interrupted portion.

All three runs left the source unchanged and preserved cue IDs, timings, positions and tags. Outputs used UTF-8 with a BOM and included Arabic direction marks. Balanced and Fast flagged the low Arabic ratio caused by Latin fixture labels. This check covers only this model, sample and CLI workflow. Provider certification is unchanged.

Provider HTTP redirects must stay on the same origin. Set the final endpoint directly if your server redirects elsewhere. A temporary endpoint from the process environment can use a stored key for a new job. Check its origin in the provider manager.

For Custom OpenAI-compatible and LibreTranslate routes, the transfer receipt lists API key use only when a key is configured. This describes planned authentication. It cannot confirm whether the service accepted a request.

Explicit backup providers apply only to the job that requested them. Gemini may discover another compatible model on HTTP 404 unless substitution is disabled or a fixed reviewer is selected. OpenRouter review keeps upstream fallback off, including when an order is set. An uncertain paid review request stays blocked for manual checking.

The Phase 31b final checks used synthetic replies and local file operations.
They confer no additional provider certification. A malformed Unicode reply
can trigger one retry of a single cue or fallback segment. A repeat failure
stops that work and keeps compatible progress. A publication or companion
file failure alone does not request another translation.

Phase 31b file-safety tests use injected translators. They add no live provider certification.

Phase 31 adds local estimate and recording-transport tests. Provider and
platform certification is unchanged. Estimation performs no translation,
inference, glossary analysis or remote review. With permission, local OCR
preparation may fetch components independently of translation.

Version 4 review packets use visible source text for current and neighboring
cues, with a protected draft and bounded supporting evidence such as speaker
labels. ASS and SSA preserve literal `<i>` and project `\h` to a space.
SRT and WebVTT omit formatting and voice tags. Hidden-only quotations are
rejected. Versions 1–3 remain available for local receipt checks only.

Phase 30C — English to Arabic QA flags standalone lowercase English words copied into Arabic dialogue. This advisory adds no translation requests or edits. Existing checks for longer script leaks remain in effect. Provider certification is unchanged.

Phase 30B — In model name modes, the prompt requests quotation marks for named places, groups, organizations and departments in Arabic, Persian, Urdu, Hebrew, Chinese, Japanese and Korean. Nyx does not insert these marks or adjust wrapping for them. Provider certification is unchanged.

Phase 30A — Model translation prompts display known language names with their language tags. Address rules use the source context across languages. Older model checkpoints restart when the prompt revision changes. Provider certification is unchanged.

Phase 30D — Simple single-break ASS dialogue with a speaker can use sentence-first layout in prefixed and compound dialogue styles. This removes the break from the model input and restores layout locally. Complex or unidentified styles retain their original handling. Provider certification is unchanged.

Nyx separates **configured**, **healthy**, and **certified**. A configured route
can still be offline; a healthy endpoint can still be untested by Nyx; and a
pipeline test does not guarantee translation quality.

The v0.6.2 matrix ran on 2026-07-15. Its historical rows describe that release only.
Later audits below retain their own limits. No row establishes current release certification.

| Route | Credential/account | Nyx status | Notes |
|---|---|---|---|
| Automatic | Depends on configured default | Historical v0.6.2 | Uses the configured default only. The revised failure behavior has offline regression coverage. |
| Agent-assisted | Signed-in compatible agent | Historical | Signed-in Codex, ten-cue SRT runs through the durable CLI and Web GUI on 2026-07-24. |
| Claude Code | Signed-in agent | Historical, Windows only | Claude Pro on 2026-12-04, external and embedded SRT, ASS and PGS/OCR. Other platforms untested. |
| Automatic free fallback | None | Historical v0.6.2 and limited Phase 21 check | The free route passed four ten-cue cases (external and embedded SRT and ASS) on 2026-12-03. These records identify neither individual backends nor platforms. |
| Google Translate — unofficial | None | Historical v0.6.2 | Keyless and unofficial; availability can change. |
| MyMemory | None for limited use | Partial | Windows: 7/10; Linux: two failed attempts, eight not run. Anonymous service may throttle. |
| LibreTranslate public/server | Server-dependent | Historical v0.6.2 | A public instance may require a key or throttle. |
| OpenRouter | API key | Historical v0.6.2 and limited later checks | See the Phase 21, Phase 31c and 2026-12-17 runs above. No full current matrix. |
| OpenAI direct | API key | Historical | The official API with gpt-4o-mini passed ten small external, embedded and OCR variants on Windows and Linux. Date not recorded. Separate from agent subscriptions. |
| Google Gemini | API key | Historical v0.6.2 | Model discovery/fallback handles changing model IDs. |
| DeepL API | API key and endpoint | **Batched transport live-unverified** | Historical per-cue test only, v0.6.2 on 2026-07-15. Native formality preferences are **live-unverified**. |
| Google Cloud Translation | API key/project | **Not tested — may fail** | No live credential certification. |
| Microsoft Azure Translator | Key, endpoint, region | Historically tested; current run blocked | The latest live attempt was rejected for authentication. A configured route is not proof that credentials still work. |
| Custom OpenAI-compatible API / local server | Endpoint/model; key may be required | Partial, loopback only. Remote unverified. | Hosted-route selector: 9/10 Windows and 10/10 Linux against the local test server. Local selector: 10/10 Windows and 9/10 Linux. The two unsuccessful embedded ASS runs returned invalid JSON. |
| Ollama | Local server/model | Partial | qwen2.5:3b passed 9/10 on each of Windows and Linux; embedded ASS did not pass. The small test model also produced poor Arabic. |
| Argos Translate | Local package or server | Historical v0.6.2 | Offline machine translation. |
| LibreTranslate local | Local server | Historical v0.6.2 | Docker stack is optional, not required by Nyx. |

Use **Providers & models** in the Web GUI to store credentials in the operating
system vault, check readiness/health, and discover models. Provider transaction
tests send only a tiny synthetic fixture and never change Nyx's recorded
certification label. They require a recorded route and a matching configured model
where applicable, exact cue IDs and placeholder order, and an Arabic letter in
each cue. Usage is retained even on failure. A recorded attempt does not prove
that the service answered or confirm the upstream model behind a gateway.
An HTTP error confirms a response even when usage is unavailable. Transport errors leave the response unknown. When no translation arrives, the GUI marks structure and script as unchecked. Quality remains unevaluated.

### Reproducing the GUI matrix

Use the same checkout, settings and frozen synthetic fixtures throughout a run.
Pass `--fixtures-cases` to both `scripts/generate_gui_certification_matrix.py`
and `scripts/run_gui_certification_matrix.py`. Omit it only for a planning
preview in the generator. Run the generator before the first attempt. The
runner submits real jobs and can incur charges. Use a fresh output directory.
Resume only matching attempts. Keep prior artifacts separate when retrying.
If supplying agent mappings, point `scripts/complete_gui_agent_cases.py` at
`live-results.json`. The helper resumes only the recorded waiting job.

Supply the generated JSON, the runner's `cases` directory and the frozen
reference folder containing `tiny.en.srt` and `tiny.en.ass` to
`scripts/finalize_gui_certification_matrix.py` via `--matrix`, `--cases`
and `--fixtures`. Specify `--json` and `--csv` for the reports.
The finalizer reads the adjacent `live-results.json` or explicit `--results`.
Keep the full 144-case plan. The runner can limit attempts with
`--only-provider` or `--only-input`. Missing attempts appear as `not-run` and
count toward `not_run`. The `complete` flag indicates coverage of every planned
case, independent of success. Exit 0 requires at least one recorded attempt
and every recorded attempt passing. Empty runs, duplicate or unknown cases,
reused job IDs, invalid plans and inconsistent evidence fail. Route and model fingerprints replace raw connection details in the
records. Keep the local case files and job reports private.
`real_outputs` excludes both `preflight_blocks` and `agent_mappings`.
A supplied mapping exercises the exchange only. Even a passing matrix needs
a recorded live run and review before a release claim changes.

Without a system vault you can clear session or plaintext keys and import
keyless endpoints. If Nyx has a record of a stored system key and the vault is
unavailable, restore vault access to verify its removal.

Do not put credentials in command histories, issue reports, screenshots, or
support bundles. See [Diagnostics and support](DIAGNOSTICS_AND_SUPPORT.md).
