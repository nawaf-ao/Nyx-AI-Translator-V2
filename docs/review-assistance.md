# Optional local review assistance

These controls live in **Review → Subtitle-only review**. Load matching original
and translated files first. They do not change normal translation defaults,
timings, ASS styles, or original files. The simple CLI menu is unchanged.

## Correction presets

Expand Bulk text correction and choose Reusable preset. Add up to 50 literal,
case-sensitive rules, displayed in execution order. Later rules see earlier
replacements: `Luffy → Zoro` followed by `Zoro → Nami` yields Nami. Preview shows
the final combined difference, not a hidden intermediate save. Choose filtered,
selected or all cues; Apply updates only the review draft, Undo restores the
whole transaction, and Save reviewed copy writes a separate file.

Enter a new JSON filename in Preset JSON path; Save preset JSON writes a portable
file without overwriting an existing one. Load preset JSON validates and loads
one without applying it. Reuse the same file for another episode; there is no
automatic season-wide overwrite. Whole-word matching uses Unicode boundaries,
not a language segmenter. Regex and markup edits are deliberately excluded.

Agents can send the same `preset` object in the `review-edit` request payload or
`nyx_review_edit` MCP tool. The existing input path/cue selection/preview hash/new
output requirements still apply. For MCP preset mode, find/replacement may be
empty strings because the preset supplies the rules.

```json
{"version":1,"name":"One Piece corrections","rules":[
  {"find":"Roronoa","replacement":"Roronoa Zoro","whole_word":true}
]}
```

## Local spelling

Choose the **translated text's language** explicitly. GUI installs include the
pure-Python Spylls engine and its en_US dictionary. For any other language,
select a trusted Hunspell `.aff` file with its same-name `.dic` alongside it,
then confirm the dictionary's language. Nyx never silently uses English instead.
No dictionary is downloaded by the check. Obtain additional dictionaries from
their maintainers (e.g. LibreOffice), respecting their licenses.

Use the correction scope to select 1–100 cues per check. Each cue is limited to
8000 characters; the request is limited to 512 KB. A local child process has a
20-second deadline; only one check runs at a time. There are at most 200 flags,
with up to three dictionary suggestions for the first 20 distinct flagged words.
Words over 64 characters are skipped. No AI tokens or outbound requests.

Add character names to Spelling exclusions. Approved **target** glossary words
are also excluded; proposals/rejected terms do not become trusted exclusions.
Findings are hints, not errors that block translation. Edit manually or use a
previewed correction. This is spelling, not grammar, gender or meaning validation.

## Memory retrieval

Old and read-only memories are searched in a streaming pass across all eligible
approved entries, not only the newest 5000. Top suggestions are retained without
loading the entire table into Python. Large unindexed databases can take time.

Build or refresh search index explicitly adds SQLite FTS5 trigram tables/triggers
in the attached memory. It does not change text, approvals or use counts.
Inserted/updated/deleted entries stay synchronized, including project edits.
The indexed route ranks up to 1000 language-scoped approved candidates from the
whole collection, then performs fuzzy comparison. This is approximate retrieval,
not a guarantee of the globally best fuzzy match. Queries shorter than three
characters use full streaming search. SQLite without FTS5 trigram can continue
unindexed. Exact automatic reuse is unchanged and never uses fuzzy scores.

## Word-form terminology suggestions

Load approved glossary JSON (or use the current review's approved terms), choose
the **source** language, and enter a source cue ID. Nyx compares Unicode word
spans with Snowball stems, ignoring markup and never joining across punctuation
or styling boundaries. Results show the actual source wording, glossary form,
approved target term and whether the match is exact or only a possible word form.

Available source algorithms: English, Arabic, German, French, Spanish, Italian,
Portuguese, Dutch, Russian, Turkish, Swedish and Finnish. Availability does NOT
mean complete native-language validation. Initial fixtures cover English,
Spanish, French and Arabic; other algorithms require broader native review.
Stemming can miss irregular forms or merge unrelated words. For example, Arabic
`كتاب`/`الكتاب` match, but `كتاب`/`كتب` are not reliably linked. No inference of
gender, identity or canonical terminology is made. Every suggestion requires
manual comparison; no translation is rewritten and exact memory is unaffected.

Expected glossary rows include `source_term`, `target_term`, and `status` set to
`approved`; an exported `entries` wrapper is also accepted. Use a glossary for
the selected source/target pair. Up to 5000 glossary entries, 200 characters per
term, 8 words per phrase and 200 matches per cue are supported.

## Research references

- [Subtitle Edit correction workflows](https://github.com/SubtitleEdit/subtitleedit/blob/main/docs/features/edit.md)
- [OmegaT glossary and spelling features](https://omegat.org/)
- [Spylls limitations and dictionary loading](https://spylls.readthedocs.io/en/latest/)
- [Snowball stemming versus linguistic roots](https://pypi.org/project/snowballstemmer/)
