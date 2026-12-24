# Speaker labels and terms for a scene (Phase 21 development)

**Who is talking?** Under Translation setup, enter the exact known names in
**Confirmed SRT speakers**, for example `Maya, Omar`. The CLI equivalent is
`--confirmed-srt-speakers "Maya,Omar"`. With this option, a leading
`[Maya] I am ready.` becomes the dialogue “I am ready.” plus the speaker name
for a prompt-capable translator. The name is **not** the addressee. Free
text-only engines get the cleaned dialogue but cannot use this extra hint.
Blank preserves existing behavior. This does not delete caption-only cues,
classify sounds, or guess who is speaking. A conservative match leaves unclear,
multi-speaker or unrecognized labels alone. Source files are never rewritten.

**Does a term mean something different in just this scene?** Advanced users
can load a glossary JSON in the existing **Glossary** field or via `--glossary`.
An approved entry may now carry a `cue_scope`. Example: in one English SRT,
cue 12 is a helm order, while a later “Port” means a harbor:

```json
{"entries":[{"source_term":"Port","target_term":"الميسرة","status":"approved",
  "cue_scope":{"source_sha256":"REPLACE_WITH_64_LOWERCASE_HEX_DIGITS",
               "target_language":"ar","first":12,"last":12}}]}
```

Use the SHA-256 of the actual **source subtitle** (not the movie). For example
in PowerShell, `(Get-FileHash -Algorithm SHA256 .\episode.en.srt).Hash.ToLowerInvariant()`.
For embedded tracks use the bytes of the extracted subtitle used by SubNyx.
First/last are inclusive, one-based positions in the parsed dialogue list.
A changed file or different target does not inherit the rule; term matching is
case-sensitive. A matching rule accompanies only that cue on prompt-capable
routes. It is not a global replacement. Conflicting approved senses for the
same term and occurrence are rejected. Keep using ordinary glossary entries
for names that mean the same thing throughout the show.

### Check a translation with your own reviewer

In **Review**, open a matching original and translated subtitle, then expand **Bilingual review with your agent**. Choose **Get next 10 cues**, give that packet to a reviewer you trust, paste the JSON reply and select **Check response**. SubNyx does not contact a provider here. If you share a packet externally, that reviewer receives the listed dialogue and context. Avoid sending private or unreleased dialogue without permission.

Each proposed change shows the source, current draft, replacement and reason. Accept or reject it; if two changes must be applied together, either decision covers both. A cue the reviewer could not decide (no clear evidence) simply keeps its draft; it is listed as an optional check and never blocks saving. A checked cue is not necessarily an approved correction. Reopen the same file pair to resume. After all cues are checked and decisions resolved, **Save approved subtitle** writes a separate reviewed file without altering the draft.

For automation use `subnyx bilingual-review --source original.en.srt --draft draft.fr.srt --ledger episode.sqlite` followed by an action:

- `packet` returns up to ten unchecked cue IDs with source, protected draft and read-only neighbors. Use `--first`, `--last` or `--limit` after `packet` to select a range.
- `record packet.json response.json` validates the reviewer's reply before recording anything. Keep the original packet. The reviewer must return its snapshot, ordered checked IDs, issues with exact source quotes, and any uncertain IDs.
- `status`, `decide 7 accept`, `decide 8 reject` and `decide 9 keep` inspect progress or record decisions; `export` writes a new copy.

The SQLite ledger contains subtitle text and editorial decisions. Keep it private. A changed source or draft requires a new ledger. The packet workflow verifies which cues a reviewer reports checking; it cannot prove the reviewer understood a line correctly.

### Optional automatic reviewer (OpenRouter)

After opening the source and draft in **Review**, expand **Automatic bilingual review · OpenRouter**. Choose a specific model (or load model choices ten at a time), a total request limit and a token allowance. **Inspect usage without sending** is local. **Send to OpenRouter & review** sends source/draft text and nearby source dialogue, not media, and can incur charges. Nothing is sent just by opening the panel. Each request checks up to ten cues. Stop after the current request, or reopen the same files to continue. In **Bilingual review with your agent**, inspect the suggestions and explicitly accept or reject them before exporting a new copy.

The request limit counts **all reserved attempts in that ledger**, including inconclusive ones. The token allowance conservatively reserves estimated input plus 2,400 possible output tokens before dispatch. Reported usage replaces the reservation when available. Unknown usage stays reserved; it is not zero. This is **not a dollar limit**. Reported cost counts only the calls for which the provider supplied a price.

```text
subnyx bilingual-review --source original.en.srt --draft draft.fr.srt --ledger episode.sqlite review-all --source-language en --target-language fr --model openai/gpt-6-luna --max-requests 1 --token-budget 10000 --allow-paid-review
```

With the same three file arguments, use `usage` to inspect the ledger or repeat `review-all` to continue under the stated cumulative limits. Exit code 2 means coverage is still incomplete (for example, the allowance ran out); inspect the JSON state. A saved response is replayed locally, even without credentials. A request with no verified response is **never silently resent**. If necessary, complete those cues via the manual packet workflow. For a confirmed quota, key or rate-limit rejection, fix the cause and use **Clear provider rejection without resending** (CLI: `acknowledge-rejection REQUEST_ID`), then start again if desired. This neither issues a request nor erases any prior reservation.

### Decide while watching

In **Review → Subtitle-only review**, load the source and its translated draft. Under **Bilingual review with your agent**, choose **Inspect suggestions in player**. If no media is open yet, select the matching movie or episode. SubNyx selects the reviewed draft; it does not send another review request.

Use **Next unresolved cue** to pause at a finding. Read the source, draft, proposed wording and reason. Accept or reject the proposal. Cues with no clear evidence keep their draft automatically; **Next unresolved cue** skips them, and **Keep draft** is only an optional acknowledgement. Linked cues are shown together and share one decision. Decisions survive reopening the same pair. Use **Refresh suggestions** after changes from another client; the CLI must use the same files and the **Ledger path for CLI** shown in the player.

The movie continues to show the draft until you **Save approved subtitle** and **Open approved copy in player**. Export requires every cue to have been checked and every finding resolved. The reviewed copy is separate; neither original subtitle is overwritten. Manual edits to the playback draft must be handled separately.
### Choosing which cues to review

If OpenRouter **did respond** but the metered reply was invalid, choose **Recheck received response without resending** (CLI: `reconsider-receipt REQUEST_ID`). This revalidates the saved reply locally. If still unusable, its cost stays recorded and the affected cues stay unchecked. Starting paid review again is a separate action. A lost connection with an unknown outcome cannot be unlocked this way.

When reviewing bitmap subtitles before translation, open the media in Playback review, select the image track and run OCR. Select any recognized cue and choose **Inspect original bitmap** next to its text. Compare the pixels even when the reported confidence is high. **Apply edit** previews the correction; **Save active** writes a separate corrected SRT. Select that SRT as the translation source. The original image file and recognition cache are not edited.

Rechecking a received invalid response is local: it does not send another request or undo its cost. If SubNyx can verify which cues were reviewed, it can keep valid proposals and mark unverifiable proposals **uncertain** for your decision. If even the cue coverage cannot be verified, the cues remain **unchecked**. An interrupted request with no confirmed response cannot be cleared this way.

When available, ASS speaker labels now travel with the dialogue being reviewed and its immediate neighbors. A speaker label tells the reviewer who said a line, not the gender or identity of the listener. For targets with a supported writing-system check, a suspicious mixed-script word is pointed out to the reviewer, not automatically rewritten. Existing review receipts remain readable.

The reviewer may quote the visible words without basic color or emphasis markup. SubNyx verifies the words in that same source cue and retains the actual source span. If a proposed edit changes just one word in an otherwise identical plain cue but omits its line breaks, SubNyx can edit that word in place and preserve the original breaks. It does not guess where to move styling, karaoke, or a dialogue turn; edits still need a decision.

For English→Arabic replies such as “You mean …?” or “You're right,” SubNyx can connect an explicit English title (for example, “Ms. Vega”) to the labelled speaker being answered. It sends the two source cue IDs only on a matched reply, not a cast list on every cue. For translation this uses the existing nearby/smart/full context modes and a prompt-capable provider; with context off it adds nothing. Bilingual review can also use the evidence to flag a clearly contradictory Arabic form for a decision. A neutral expression is fine. The feature does not infer gender from a name, automatically overwrite subtitles, or resolve unlabelled conversations.

Use **Every cue** to check coverage across the whole draft. **Only locally flagged cues** is cheaper, but a fluent mistranslation may produce no local warning. **Cue range** is useful for a single scene. Completing a range or flagged selection does not certify the rest of the file. In the CLI, use `--scope flagged` or `--scope range --first 5 --last 14` on the packet or review-all action. For `review-all`, use `--scope range` with at least one bound. Omitting either the scope or both bounds stops the command before it sends any cues. Use `--scope all` without bounds to review the whole file. Packet paging is unchanged.

Confirm both language codes. For example, `en` and `ar` explicitly tell the reviewer that a draft still in English is not an Arabic translation. An optional approved scene glossary (`--approved-glossary terms.json`) supplies terms only for the matching source file, language, and cue occurrence. If you need to compare different terms or a different language pair after review starts, use a new ledger. Checking coverage does not mean every translation is correct.
