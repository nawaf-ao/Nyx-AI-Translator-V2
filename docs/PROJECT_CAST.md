# Project cast sheets

Open a project and select **Names and cast**. The **Project cast list** shows that project’s saved names and aliases. You can edit them directly or choose a local JSON file and select **Load cast file**. A draft stays in the editor for review. Loading a file or drafting a list does not save it.

Nyx asks before replacing an unsaved cast draft when you open a different project, create, duplicate or relocate a project, load a cast file or generate another draft. Choose **Cancel** to keep your draft. If you made it without an active project, copy the text before opening a project so you can paste it back afterward. Closing and reopening **Project cast list** keeps unsaved changes.

Use **Preview changes** to check added, changed and removed names. **Apply to this project** replaces the saved list. Approving an empty list removes the cast. No movie directory is searched.

Before a browser reload, tab close or Nyx restart, wait for a successful save or copy the draft to a private file. Always copy a standalone draft first. Nyx cannot recover unsaved cast text after the page closes.

    {"version":1,"cast":[{"name":"Nami","gender":"female","aliases":["Navigator"]},{"name":"Luffy","gender":"male"}]}

The older format (just the list of entries) is also accepted. Choose male, female, nonbinary, unspecified or unknown. Unknown and unspecified entries are stored without generating gender hints. A shared alias that identifies two people blocks the import until you resolve it.

Use the active project in the translation workspace. A named mention can get an agreement hint; a known speaker is identified as the speaker, **not** the person addressed. A title or a nearby person's name is not sufficient evidence. Unmatched cues get no cast field. Direct machine-translation services such as Free do not take these prompts. The initial supported target codes are ar, he, fr, es, it, pt, de, ru, uk, pl, cs, el, ro and hi. This is a scoped aid, not automatic gender detection or a guarantee of model accuracy.

For CLI users and agents:

    nyx-translator project-cast --project "One Piece.nyx-project"
    nyx-translator project-cast --project "One Piece.nyx-project" --file cast.json
    nyx-translator project-cast --project "One Piece.nyx-project" --file cast.json --approve DIGEST_FROM_PREVIEW

Each command returns JSON. Read the changes before approving. Use the normal agent translation command with its explicit `--project` option to translate with the saved sheet.

## Cast sheet in the TV/movie context (v0.19, Phase 24)

A cast sheet no longer needs a project. Give it with the job:

- **GUI:** Translate → *Context, glossary & memory* → **Cast sheet** (one person per line: `name, gender, aliases separated by semicolons, optional note`) and/or **Cast sheet file** (JSON or CSV).
- **CLI:** `nyx-translator Episode.en.srt --target ar --show-name "Dexter: Resurrection" --cast cast.csv`
- **Agents / MCP:** add `"cast": [{"name": "...", "gender": "female", "aliases": []}]` or `"cast_file": "cast.csv"` to the translate/start payload.

CSV format (header required):

    name,gender,aliases,note
    Debra Morgan,female,Deb,Dexter's sister
    Dexter Morgan,male,Dexter,

Gender: `female`, `male`, `nonbinary`, `unspecified` or `unknown` (`f`/`m` are accepted). A note is optional, at most 100 characters of plain text. Names are at most five words; anything that reads like an instruction is rejected.

What the model receives: the per-line hint when a person on the sheet is named in that line. The per-scene list is **off by default since Gate 4** (the dev gain was not confirmed on held-out). It is an opt-in for subtitles with unusual names: GUI **Also send the cast list for each scene**, CLI `--cast-scene-list`, config `general.cast_scene_list`. When it is turned on, each batch gets one neutral list of the people the sheet knows who are **named or speak in the batch or within two lines of it** ("People in this scene … facts about these people only; they do not say who is speaking or who is spoken to"), plus the existing per-line hint when a person is named in that line. People with an unknown gender are never sent. Nothing is sent for lines where nobody on the sheet appears, Free/DeepL routes receive nothing, and only gendered targets (ar, he, fr, es, it, pt, de, ru, uk, pl, cs, el, ro, hi) use it. The privacy receipt counts the cast facts sent (by gender, never names).

### Series memory

Tick **Series memory** (CLI `--series-memory`, payload `"series_memory": true`) together with a show/media name. Nyx keeps, on this computer only, one folder per show with its cast sheet, approved glossary and translation memory, and reuses them for every episode with the same show name. A cast given with the job is merged into the series cast (the newer entry wins for the same name). An approval allows reuse when the exact source, language pair and local context match. A repeated phrase can have different neighbours or speaker evidence in another episode. Contextless entries remain suggestions. Existing series rows require no conversion.

    nyx-translator series                                  # list series
    nyx-translator series --show "Dexter: Resurrection" --import-cast cast.csv
    nyx-translator series --show "Dexter: Resurrection" --export-cast cast.csv
    nyx-translator series --show "Dexter: Resurrection" --source-language en --target-language ar --import-glossary glossary.json

Cast facts are shared across the show. Glossary renderings are private to the language pair.
Older unlabelled glossary files are kept intact but not used automatically. Preview a migration with
`nyx-translator series --show SHOW --source-language en --target-language ar --assign-legacy --preview`;
remove `--preview` only after checking the pair. Existing pair-specific approvals take precedence.

### Draft a cast sheet from a subtitle (optional)

    nyx-translator cast-draft --input Episode.en.srt --out cast-draft.csv            # one small OpenRouter request
    nyx-translator cast-draft --input Episode.en.srt --out cast-draft.csv --local-only  # names only, no request

Names are collected locally. A draft keeps a gender only if the cited line contains matching evidence (a pronoun, title or relationship), has no conflicting gender signal and names the candidate on that line or an adjacent line. These checks cannot establish who a pronoun refers to. Uncertain entries stay `unknown`. The draft is never used until you check it and load it as a cast sheet.

### Guidance for agents filling a cast sheet

1. Ask the user first; use their names and genders as given.
2. Otherwise read the show's public cast page (for example its Wikipedia cast section or IMDb page) **one page at a time**, never by bulk scraping.
3. Take a gender only from the page's own wording for that character ("his sister", "she", "Mrs."). If the page does not say, write `unknown`. Never guess from a first name or an actor.
4. Leave out aliases that reveal a secret identity the dialogue has not revealed (for example a killer's nickname), and names that are also common words ("Hit", "Land").
5. Show the sheet to the user before translating with it.


## Glossary approvals and transfer

An approved `en` → `ar` entry also applies to an `en-US` → `ar-SA` job. A regional label requires that exact region. At the same cue scope, a regional entry takes precedence over the base language. A missing or automatic source is language-independent. Mixed or unresolved inputs skip source-specific entries. Plain JSON maps remain usable. Pair-specific job entries override series terms. Series import accepts global renderings for the selected pair and leaves cue-restricted entries in their original file.

Use lowercase for ordinary terms that may start a sentence. Capitalized entries require an uppercase initial in the source, so `Will` does not match `I will go`. Occurrence-specific terms and their approved aliases use exact spelling. A narrower matching cue range takes precedence. These are review hints and prompt context. Nyx never substitutes an approved word blindly.

Project JSON, CSV and Nyx TMX transfers preserve `cue_scope` (source SHA-256, target language, inclusive first and last cue numbers) and `approved_aliases`. CSV uses JSON in those cells. TMX uses Nyx properties that other tools may discard. Keep the original when exchanging with another application. Preview before replacing entries and check for ambiguous aliases or language pairs.
