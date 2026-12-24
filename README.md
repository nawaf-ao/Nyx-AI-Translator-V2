# SubNyx — AI Subtitle Translator

[What’s new in 0.22.0](CHANGELOG.md) · **Formerly Nyx AI Translator.** [See what changed in 0.21.0](docs/MIGRATION_V0.21.0.md).

**English** · [العربية](docs/README.ar.md) · [Features](#features) · [Live Review](#live-review) · [Install](#install) · [AI agent guide](docs/AGENT_INTEGRATION.md)

**SubNyx is an AI subtitle translator for movies and series.** Translate an SRT, ASS or WebVTT file, a subtitle track inside a video or a whole season. Use the local Web GUI, command line or an AI agent on Windows, macOS and Linux.

SubNyx keeps the timing, styles and positions on your computer. It gives each line an ID, sends the dialogue and selected context to the translator, then matches the answers to the original lines. If a reply skips a line, SubNyx can request just that missing translation.

![SubNyx reads subtitles, separates the dialogue, translates batches, checks replies, rebuilds the file and opens it for review](assets/nyx/workflow-en.svg)

## Features

[See Live Review in action](#live-review) · [Feature and command reference](docs/FEATURES.md) · [Guide for AI agents](docs/AGENT_INTEGRATION.md)

### What sets SubNyx apart

- **[Live Review](#live-review)** · Follow the video line by line, click a subtitle to jump to its scene and see edits immediately.
- **[Translate the dialogue, keep the timing](#how-a-subtitle-becomes-a-translation)** · SubNyx separates dialogue from file structure, then puts each translation back into its original timed cue.
- **[Keep signs in place](#what-happens-to-a-sign)** · Translate signs alongside dialogue while preserving their ASS and SSA positions, layers, timing and effects.
- **[Recover missing translations](#when-a-reply-skips-a-line)** · When a reply is incomplete, SubNyx can keep valid translations and request just the missing lines.
- **[Four quality presets](#fast-balanced-refined-and-best-quality)** · Choose Fast, Balanced, Refined or experimental Best quality to set batch size, context and review depth.
- **[Compare translators on your dialogue](#compare-translators-and-choose-backups)** · Run the same 3–20 cues through selected providers, rate the results and set a project default.
- **[Cross-episode consistency checks](#check-a-season-for-inconsistencies)** · Compare original and translated episodes locally to find missing approved terms and source words that may remain untranslated.
- **[Read picture subtitles with OCR](#choose-a-track-and-read-picture-subtitles)** · Convert embedded Blu-ray PGS tracks or standalone SUP files into editable SRT subtitles locally with Tesseract.

### What the translator knows

- **[Show and story context](#give-the-translator-the-story-behind-the-dialogue)** · Give the translator a title, the premise and character relationships. Type notes or load a text or Markdown file.
- **[Smart context](#how-smart-context-works)** · When a scene spans batches, the model can see nearby dialogue and earlier lines paired with their translations.
- **[Story details from a `.nfo` file](#read-a-synopsis-from-a-local-media-file)** · Optionally read the title, genre and plot from a local Kodi or Jellyfin file and share them with the translator.
- **[Running story summary](#carry-the-story-across-batches)** · With Smart or Full, supported models can summarize each batch as they translate and use recent summaries in later batches.
- **[Cast lists and aliases](#cast-lists-and-speaker-labels)** · Enter character names, aliases, genders and short notes for one translation, or load a CSV or JSON file.
- **[Series memory](#share-terminology-across-episodes)** · Reuse your cast, approved terms and translations across episodes by enabling series memory under the same show name.

<details>
<summary><strong>Explore more features by task</strong></summary>

<details>
<summary><strong>Live Review</strong></summary>

- **[Compare tracks by time](#video-playback-and-track-matching)** · Click either side of a timed pair to pause at the scene. The original stays read-only and a dash marks uncertain matches.
- **[Find subtitle tracks](#video-playback-and-track-matching)** · List embedded tracks and matching files beside the video, put preferred languages first or add a separate file.
- **[Styled and overlapping subtitles](#video-playback-and-track-matching)** · Preview ASS and SSA effects with libass. Simultaneous SRT or WebVTT lines stack as plain text, with the latest cue highlighted.
- **[Find warnings during playback](#follow-playback-or-jump-to-a-line)** · Step through style or readability warnings. Searching, scrolling or editing pauses auto-scroll so you can stay on a line.
- **[Recover review drafts](#recover-a-review-draft)** · Reopen the same video and track, choose a matching draft and compare flagged edits with the original before confirming them.
- **[Edit history by track](#apply-an-edit-and-save-a-copy)** · Restore an original line or undo and redo edits separately for each track. Outside text fields, use Ctrl+Z and Ctrl+Y.
- **[Save reviewed copies](#apply-an-edit-and-save-a-copy)** · Save one track with Ctrl+S or all edited tracks together. SubNyx leaves the original subtitles and video unchanged.
- **[Playback in the browser](#video-playback-and-track-matching)** · When the browser cannot play a video directly, SubNyx can prepare a temporary local copy. You can cancel preparation.

</details>

<details>
<summary><strong>Text editing and spelling</strong></summary>

- **[Review without video](#review-two-files-without-video)** · Edit the translation beside the original, expand a cue to see nearby dialogue, speakers and approved terms, then save a separate copy.
- **[Reusable bulk corrections](#fix-repeated-wording-and-check-spelling)** · Preview ordered replacements on selected cues, filtered results or the whole file. Undo them together or save up to 50 rules in JSON.
- **[Filter and dismiss warnings](#review-two-files-without-video)** · Search both texts and filter by severity or readability. Dismissed warnings stay hidden on later runs for unchanged text.
- **[Reading speed and line length](#check-the-translation-before-delivery)** · Both editors compare characters per second, longest line and line count with your limits.
- **[Local spellcheck](#fix-repeated-wording-and-check-spelling)** · Check up to 100 cues with the bundled US English dictionary or your own Hunspell dictionary. SubNyx skips approved glossary words and names you exclude.
- **[Find word forms](#fix-repeated-wording-and-check-spelling)** · In 12 source languages, SubNyx suggests possible forms of approved glossary terms for you to verify.
- **[Approve terms while editing](#glossary-series-memory-and-translation-memory)** · Compare proposed names and terms with the translation and approve or reject each suggestion in the editor.
- **[Edit subtitle tags](#review-two-files-without-video)** · Use Text only to adjust ASS positioning or ruby pronunciation guides. Live Review protects hidden formatting while you edit.
- **[Standalone review page](#review-two-files-without-video)** · Launch the local editor from the command line with an original, its translation and an optional review CSV.

</details>

<details>
<summary><strong>Context and speakers</strong></summary>

- **[Choose how much dialogue to share](#how-smart-context-works)** · Nearby adds up to three cues per side. Full extends Smart when space allows. None still permits notes, terminology and speaker hints.
- **[Context budget and usage](#how-smart-context-works)** · Allow 100–20,000 estimated tokens per request for context. Matching terms take priority. Check how many earlier translations fit or were left out.
- **[Speaker names in subtitle files](#cast-lists-and-speaker-labels)** · SubNyx reads names from the Name or Actor field in ASS and SSA files and from WebVTT voice tags.
- **[Known speakers in SRT](#cast-lists-and-speaker-labels)** · Confirm which names in square brackets to separate from the start of single-speaker dialogue, or leave the field blank to keep them.
- **[Dialogue turns in one cue](#who-speaks-and-who-is-listening)** · SubNyx counts lines that start with a dash to tell compatible models how many dialogue turns a cue may contain.
- **[Clues about the listener](#who-speaks-and-who-is-listening)** · For some English replies translated into Arabic, a speaker change and a title used in direct address can help identify the listener.

</details>

<details>
<summary><strong>Cast and projects</strong></summary>

- **[Build a cast list locally](#build-a-cast-list-from-subtitles)** · Collect recurring capitalized names from a subtitle file on your computer. Each character’s gender stays unknown until you specify it.
- **[AI suggestions for the cast](#build-a-cast-list-from-subtitles)** · Set a spending limit and authorize SubNyx to send selected lines to OpenRouter for suggestions about each character’s gender. Review them before use.
- **[Preview cast changes](#cast-lists-and-speaker-labels)** · Check additions, edits, removals and aliases shared by several characters before replacing the project cast list.
- **[Gender hints for each line](#cast-lists-and-speaker-labels)** · For supported target languages, a matching name or alias can tell the model the gender of a speaker or someone mentioned in the dialogue.
- **[Cast for the current scene](#cast-lists-and-speaker-labels)** · Include known characters who speak or are mentioned in the batch or within two cues on either side.
- **[Portable series projects](#keep-a-series-consistent)** · Keep terminology, notes and episode history in a `.nyx-project` folder. Change the languages, style or output for one job without replacing project defaults.
- **[Manage project folders](#manage-and-recover-a-project)** · Duplicate, move, archive or restore a project. Marking it deleted leaves your media and translated files in place.
- **[Project checks and recovery](#manage-and-recover-a-project)** · Project Doctor checks for missing files and damaged databases. SubNyx can restore unreadable settings, cast or glossary files from valid backups.

</details>

<details>
<summary><strong>Glossaries and terminology</strong></summary>

- **[Preferred translations](#glossary-series-memory-and-translation-memory)** · Attach a JSON glossary or approve project terms to guide the translator and flag missing wording during review.
- **[Find recurring terms locally](#glossary-series-memory-and-translation-memory)** · Scan one subtitle file for repeated names and words, with counts and sample cue IDs for each suggestion.
- **[AI glossary suggestions](#glossary-series-memory-and-translation-memory)** · Request a separate analysis per target language or let supported models propose terms as they translate, using extra output tokens without a separate request.
- **[Scene-specific meanings](#choose-where-a-term-applies)** · When a word changes meaning, use the JSON glossary to limit one translation to a range of cues in a specific file and target language.
- **[Regional terminology](#choose-where-a-term-applies)** · Set preferred wording by language pair. Within the same scope, a matching regional entry takes priority over a general one.
- **[Spelling variants and case](#choose-where-a-term-applies)** · Group aliases under one approved translation and catch conflicting approvals. Capitalize glossary names to avoid matching ordinary lowercase words.
- **[Project terminology](#choose-where-a-term-applies)** · Search glossary and memory entries by text or status, edit translations and notes, then approve, reject or delete entries.
- **[Merge glossary entries](#choose-where-a-term-applies)** · Merge compatible entries without aliases, keeping the first selected translation, all notes and the highest confidence score.
- **[Exchange glossaries and translation memories](#choose-where-a-term-applies)** · Export project entries as CSV, JSON or TMX, or preview an import and choose whether to skip or replace conflicting entries.

</details>

<details>
<summary><strong>Translation memory and season checks</strong></summary>

- **[Reuse approved dialogue](#reuse-a-line-or-compare-similar-wording)** · SubNyx can reuse an approved translation automatically when the normalized source text, language pair and surrounding context match.
- **[Repeated dialogue in one scene](#reuse-a-line-or-compare-similar-wording)** · SubNyx can translate a repeated line just once when the surrounding dialogue, speakers and other clues match.
- **[Compare similar phrases](#reuse-a-line-or-compare-similar-wording)** · Check similarity scores and differences in numbers, capitalization or English negation before copying an approved translation.
- **[Local translation memory](#reuse-a-line-or-compare-similar-wording)** · Choose a new or existing SQLite file and review the translations SubNyx saves as proposals before approving them for reuse.
- **[Correct a saved translation](#reuse-a-line-or-compare-similar-wording)** · Editing the translation preserves its context. Changing the wording of the source or the language pair leaves the entry available only as a suggestion.
- **[Faster memory searches](#reuse-a-line-or-compare-similar-wording)** · Build or refresh a local index to speed up searches in large translation memories without changing approved entries.
- **[Build a season glossary](#check-a-season-for-inconsistencies)** · Set a minimum episode count for recurring names and phrases. Translate selected terms and save them to series memory or export the draft as JSON.
- **[Overrides for one episode](#share-terminology-across-episodes)** · Choose a separate memory file or give a job’s glossary entries priority over matching terms from the series.
- **[Update the series cast](#share-terminology-across-episodes)** · See how many names a project cast will add or update before merging it. Import or export cast lists as JSON or CSV.
- **[Series glossary files](#share-terminology-across-episodes)** · Preview counts of new and changed terms before import, or export approved terms by language pair as JSON.
- **[Older series terms](#share-terminology-across-episodes)** · Copy terms saved without language labels to a chosen language pair while keeping its existing approvals.
- **[Resolve season warnings](#check-a-season-for-inconsistencies)** · Search by episode, cue or wording. Accept a variant, dismiss a warning or correct a separate copy after SubNyx verifies the files are unchanged.

</details>

<details>
<summary><strong>Formatting, names and language</strong></summary>

- **[Protect tags and line breaks](#how-subnyx-protects-subtitle-formatting)** · SubNyx substitutes temporary markers for protected tags and breaks, then checks their order when rebuilding each cue.
- **[Preserve WebVTT structure](#how-subnyx-protects-subtitle-formatting)** · Translate visible text while keeping cue identifiers, timing settings, voice tags, style blocks and notes.
- **[ASS drawings](#how-subnyx-protects-subtitle-formatting)** · SubNyx preserves vector drawings. If an event mixes drawing commands with dialogue, SubNyx leaves it untranslated and warns you.
- **[Inline emphasis](#italics-and-other-inline-styles)** · SubNyx removes safe inline bold, italics, underline and strikethrough by default. Keep them or let SubNyx decide by script.
- **[Match emphasis to the translation](#italics-and-other-inline-styles)** · Compatible models can translate eligible sentences as a whole. SubNyx restores emphasis where it can identify the translated phrase unambiguously.
- **[Format character names](#names-text-direction-and-credits)** · Add quotes or parentheses to approved or AI-detected names, or leave names unmarked. Compatible models default to parentheses, direct machine translation to no formatting.
- **[Tone and forms of address](#tone-formality-and-arabic-agreement)** · Choose Natural, Formal, Anime or Literal. Where supported, request formal or familiar address or let the model judge each scene.
- **[Language profiles](#tone-formality-and-arabic-agreement)** · Use automatic guidance for Arabic, German, French, Spanish, Russian or Hebrew, or select the Universal profile.
- **[Arabic gender agreement](#tone-formality-and-arabic-agreement)** · For English to Arabic with compatible models, use context, request a recheck of doubtful lines or prefer masculine forms when evidence is unclear.
- **[Right-to-left text and hidden marks](#names-text-direction-and-credits)** · SubNyx removes direction overrides, preserves joining controls and adds direction marks for right-to-left text. Compatible ASS players can choose direction per line.
- **[Arabic, Persian and Urdu punctuation](#names-text-direction-and-credits)** · SubNyx adjusts punctuation in these languages while preserving numeric separators and English-only lines.
- **[SubNyx credit line](#names-text-direction-and-credits)** · Add your name beneath the fixed SubNyx credit for a single translation.

</details>

<details>
<summary><strong>Quality checks and readability</strong></summary>

- **[Check strictness](#check-the-translation-before-delivery)** · Choose Relaxed, Normal or Professional for local checks independently of the translation quality preset.
- **[Numbers and dialogue turns](#check-the-translation-before-delivery)** · Local checks flag changes in numbers, unmatched brackets and exchanges where two speakers may have merged into one.
- **[Untranslated passages](#check-the-translation-before-delivery)** · Spot words that may still be in the source language and unexpected writing systems in the translation.
- **[Unexpected model replies](#check-the-translation-before-delivery)** · SubNyx checks for assistant commentary, error messages, stray JSON and suspiciously identical translations of different lines.
- **[Reading limits and line balance](#check-the-translation-before-delivery)** · Set reading speed, duration and line limits, and flag uneven lines or translations that grow too long compared with the source.
- **[Balance line breaks](#check-the-translation-before-delivery)** · Let SubNyx redistribute words across two lines where safe while preserving the cue’s timing and style.
- **[Misplaced breaks](#check-the-translation-before-delivery)** · SubNyx flags lines left empty or reduced to punctuation and can repair misplaced breaks in simple two-line SRT dialogue.
- **[Netflix Arabic checks](#check-arabic-dialogue-in-context)** · Flag dialogue that exceeds reading limits or breaks punctuation and speaker formatting rules. SubNyx skips recognized signs, songs and titles.
- **[Shorten Arabic dialogue](#check-arabic-dialogue-in-context)** · With Netflix Arabic checks on, request one shorter version per long cue. SubNyx checks names, numbers, negation and forms of address before accepting.
- **[Arabic names and forms of address](#check-arabic-dialogue-in-context)** · Local English-to-Arabic checks flag possibly missing names and conflicting titles, gender or dual forms without rewriting the draft.
- **[Final subtitle check](#how-subnyx-protects-subtitle-formatting)** · SubNyx rechecks the text and cue structure after changes such as formatting names or adding a credit.

</details>

<details>
<summary><strong>Revisions and second opinions</strong></summary>

- **[Selective revisions](#choose-a-reviewer-or-check-an-existing-draft)** · Refined and Best quality can automatically revise flagged lines before saving. SubNyx keeps the draft if a revision drops protected details.
- **[Separate reviewer](#choose-a-reviewer-or-check-an-existing-draft)** · Choose a different service or model for selective revisions. SubNyx needs your explicit consent to send it the original and draft.
- **[Limit selective revisions](#choose-a-reviewer-or-check-an-existing-draft)** · Cap the total number of cue reviews, including stricter rechecks. SubNyx remembers usage when you resume.
- **[Best quality second opinion](#fast-balanced-refined-and-best-quality)** · After saving, experimental Best quality sends higher-risk cues to OpenRouter for paid review. If SubNyx cannot determine the source language, it sends every eligible cue.
- **[Full review](#fast-balanced-refined-and-best-quality)** · Request a paid OpenRouter opinion on every eligible cue with any preset. With Best quality, you get one enhanced review.
- **[Second opinion model](#fast-balanced-refined-and-best-quality)** · Choose an OpenRouter reviewer for Best quality or Full review. For Best quality, you can also set reasoning effort in the configuration file.
- **[Review an existing draft](#choose-a-reviewer-or-check-an-existing-draft)** · Send flagged cues, a range or all eligible cues to OpenRouter for paid review with nearby source dialogue.
- **[Review budget and usage](#choose-a-reviewer-or-check-an-existing-draft)** · Set a request limit and an estimated token allowance for each file pair. Usage carries over between sessions. Stop after the current request if needed.
- **[Resume a blocked review](#choose-a-reviewer-or-check-an-existing-draft)** · Recheck a stored reply locally or clear a rejection after fixing a credit, sign-in or rate limit issue. Neither action resends the text.
- **[Review with your own agent](#decide-which-suggestions-to-keep)** · Copy up to ten original cues and their translations to your agent, then paste its JSON reply into SubNyx for validation.
- **[Review suggestions during playback](#decide-which-suggestions-to-keep)** · Pause to compare a suggestion with the scene, jump to the next unresolved cue or preview the approved copy.
- **[Linked corrections](#decide-which-suggestions-to-keep)** · When a suggestion moves words between cues, accept or reject the related changes together to avoid losing or repeating a phrase.
- **[Uncertain suggestions](#decide-which-suggestions-to-keep)** · Inspect cues where the reviewer lacked clear evidence of an error. SubNyx keeps the draft for those cues.
- **[Save review decisions](#decide-which-suggestions-to-keep)** · Read each explanation and accept or reject the suggested edit. Reopen the same files to resume and save accepted changes in a separate subtitle file.

</details>

<details>
<summary><strong>Files, video tracks and OCR</strong></summary>

- **[Input checks](#start-with-a-file-or-a-season)** · SubNyx flags damaged characters and stray text, and stops before translation if it finds invalid time ranges.
- **[Encoding preview](#choose-a-track-and-read-picture-subtitles)** · Compare up to three samples of garbled text before choosing an encoding such as Windows-1256 for Arabic.
- **[Check the source language](#start-with-a-file-or-a-season)** · Compare track labels with local dialogue samples and override an incorrect language guess.
- **[Find the dialogue track](#choose-a-track-and-read-picture-subtitles)** · See why SubNyx prefers a full dialogue track over signs, inspect languages and formats, or select a track by number.
- **[MP4 and MOV text tracks](#protect-existing-subtitles)** · Extract a timed SRT from a `mov_text` track without changing the video.
- **[OCR for difficult images](#choose-a-track-and-read-picture-subtitles)** · Choose from 13 OCR languages and scripts, including Arabic and both Chinese scripts. SubNyx can retry unclear images with different contrast and layout settings.
- **[Verify OCR against the picture](#choose-a-track-and-read-picture-subtitles)** · Jump to uncertain readings during playback. Compare the original image and correct blank lines or missing end times in the SRT.
- **[Reuse recognized text](#choose-a-track-and-read-picture-subtitles)** · SubNyx stores OCR results separately so a different translation can reuse the same recognized text.

</details>

<details>
<summary><strong>Seasons, languages and output</strong></summary>

- **[Choose one source per episode](#folder-filters-and-multilingual-output)** · Scan subfolders, including TS and M2TS files. Check each episode’s track or subtitle file and select those ready to translate.
- **[Skip translated episodes](#folder-filters-and-multilingual-output)** · Skip only verified SubNyx outputs, skip any valid matching subtitle or translate again.
- **[Multiple target languages](#folder-filters-and-multilingual-output)** · Use a separate translation pass and output file per language, including supported language codes missing from the menu.
- **[Bilingual subtitles](#folder-filters-and-multilingual-output)** · Show the original line above its translation in the same subtitle file without another translation request.
- **[Never overwrite](#protect-existing-subtitles)** · Keep the source intact and save a numbered copy beside it if the language-specific filename is already taken.

</details>

<details>
<summary><strong>Translation services and models</strong></summary>

- **[AI models and custom endpoints](#choose-a-translation-service)** · Use OpenAI, Gemini, OpenRouter or a compatible server. Where supported, browse available models for translation and review.
- **[Direct translation services](#choose-a-translation-service)** · Connect DeepL, Google Cloud Translation, Azure or LibreTranslate. Supported languages and context controls vary by service.
- **[Online translation without a key](#choose-a-translation-service)** · Use unofficial Google Translate with MyMemory as a fallback where available, or choose one service explicitly.
- **[Offline translation](#choose-a-translation-service)** · Use an installed Argos language pair, Ollama or a local server. Check that optional reviewers and backups stay local too.
- **[Translate through an agent session](#use-subnyx-with-an-ai-agent)** · A signed-in Codex, Hermes or Claude Code session translates batches using its own quota while SubNyx checks and rebuilds the file.
- **[Check a provider before a full episode](#check-a-provider-before-translating)** · Distinguish saved settings, a current connection and a past translation test. An optional three-cue test can use quota.
- **[Credential storage](#check-a-provider-before-translating)** · Keep a key for one SubNyx session or save it in the operating system’s credential vault where available.
- **[OpenRouter host selection](#check-a-provider-before-translating)** · Order hosts, allow or block host switching and prioritize price, response time or output speed.
- **[Reasoning effort](#check-a-provider-before-translating)** · Choose a reasoning level for supported OpenRouter models and account for extra time and token use.

</details>

<details>
<summary><strong>Cost, privacy and speed</strong></summary>

- **[See who receives what](#estimate-costs-and-see-what-leaves-your-computer)** · Check which services may receive dialogue, notes, cast details, metadata and drafts for each target language.
- **[Estimate before sending](#estimate-costs-and-see-what-leaves-your-computer)** · Preview batches, requests and token counts locally, including for embedded text tracks. Add input and output prices when costs are unknown.
- **[Estimated and actual usage](#estimate-costs-and-see-what-leaves-your-computer)** · Compare the job estimate with reported usage, including retries, repairs and extra review requests when available.
- **[Scene-aware batching](#batch-size-scene-boundaries-and-speed)** · Split at pauses, pack more lines into each request or choose fixed batches while keeping the original timecodes.
- **[Concurrent batches and pacing](#batch-size-scene-boundaries-and-speed)** · Set concurrent batches per file and the wait between requests. Context and provider settings can lower the limit.
- **[Whole-request token limit](#limit-the-complete-request)** · Allow for instructions, context, dialogue, reply space and a safety margin when planning each model call.

</details>

<details>
<summary><strong>Reply checks, retries and backup translators</strong></summary>

- **[Reject unexpected cue IDs](#how-a-subtitle-becomes-a-translation)** · If a reply contains an unknown ID, SubNyx can detect it before rebuilding the file instead of assigning text by position.
- **[Recover from a failed batch](#when-a-reply-skips-a-line)** · SubNyx can explain the error on retry or split a failed request. Unresolved lines can keep the original text and a warning.
- **[Automatic backoff](#when-a-job-goes-wrong)** · When a supported service limits requests, SubNyx waits, reduces concurrency and gradually increases it as requests succeed.
- **[Backup translators](#compare-translators-and-choose-backups)** · Set the order of fallback services and check which provider actually received the dialogue if the first one failed.

</details>

<details>
<summary><strong>Jobs and recovery</strong></summary>

- **[Draft preview](#job-history-reports-and-benchmarks)** · See recent original lines beside their draft translations as each batch finishes, before final checks.
- **[Stop safely or force a stop](#job-history-reports-and-benchmarks)** · Pause and resume a running job, let the current request finish before stopping or force a stop if it stalls.
- **[Retry counts](#when-a-reply-skips-a-line)** · See separate counts for network retries, repeated batches and batch splits in job details when available.
- **[Find a previous result](#job-history-reports-and-benchmarks)** · Search jobs by filename or status, inspect each episode’s output path and archive or restore finished jobs.
- **[Check interrupted jobs on restart](#resume-a-season-or-retry-selected-files)** · When SubNyx reopens, it looks for saved results without automatically resending translation requests.
- **[Resume by language](#when-a-job-goes-wrong)** · With checkpoints enabled, resume each target language from compatible progress saved for the same input and settings.
- **[Retry an interrupted job](#resume-a-season-or-retry-selected-files)** · When you choose Retry, SubNyx checks which completed translations it can safely reuse before sending more work.
- **[Resume a season or retry selected files](#resume-a-season-or-retry-selected-files)** · Use the previous run ID for unfinished episodes or retry only selected files that failed or needed OCR.
- **[Repeat a completed job](#resume-a-season-or-retry-selected-files)** · Start a separate translation using the completed job’s original output settings.
- **[Recover a failed save](#when-a-job-goes-wrong)** · After a failed single-file save, check the recovered copy against the episode and track before saving it without retranslating.

</details>

<details>
<summary><strong>Reports, agents and automation</strong></summary>

- **[Cue and job reports](#job-history-reports-and-benchmarks)** · Export timing, source, translation and warning severity by cue in CSV, or save a JSON job summary with file paths and languages.
- **[Folder reports](#job-history-reports-and-benchmarks)** · Filter an HTML report by status or open the accompanying jobs CSV to compare results across files.
- **[Report and progress folders](#job-history-reports-and-benchmarks)** · Choose separate locations for reports and progress files while keeping translations beside the originals.
- **[Terminal menu and scripting](#use-subnyx-with-an-ai-agent)** · Use numbered prompts for one file or video track, or script repeatable translations across folders with the CLI.
- **[JSON and MCP automation](#use-subnyx-with-an-ai-agent)** · Let an agent inspect files, estimate, start jobs, monitor progress and retrieve reports through structured commands or 23 MCP tools.
- **[Track automated jobs](#reconnect-to-an-automated-job)** · Reuse the same submission key for an identical start request and reconnect by job ID after a disconnect.
- **[Preview edits from an agent](#reconnect-to-an-automated-job)** · Inspect matches first, then use the returned preview ID to apply the change to a separate file.
- **[Benchmark saved corrections](#job-history-reports-and-benchmarks)** · Compare results against your own correction records with the benchmark CLI and reuse cached judgments.

</details>

<details>
<summary><strong>Interface, setup and support</strong></summary>

- **[Ten interface languages](#more-help)** · Switch languages without changing translation settings, with right-to-left layouts for Arabic and Persian.
- **[Keyboard navigation](#more-help)** · Skip to the main content, move between controls by keyboard and read errors in a text summary.
- **[Searchable help](#more-help)** · Find a feature in Help and jump to its control when it is available.
- **[Windows setup and repair](#install)** · Set up Python, media tools and English OCR together. Rerun setup to repair SubNyx or uninstall while keeping preferences and history by default.
- **[Check and repair dependencies](#settings-tools-and-support)** · Identify missing tools such as FFmpeg or MKVToolNix, install them where supported or see commands for your system.
- **[Prepare OCR for offline work](#settings-tools-and-support)** · Download verified language files before going offline. Manage the Windows OCR installation separately.
- **[Transfer job defaults](#settings-tools-and-support)** · Override preferences for one job or move them to another computer as JSON without transferring or replacing saved keys.
- **[Settings recovery](#settings-tools-and-support)** · SubNyx can upgrade older settings and restore a valid backup if the current file becomes unreadable.
- **[Storage and history cleanup](#settings-tools-and-support)** · Inspect disk usage, clear eligible caches, old logs and temporary files, and trim job history without deleting finished subtitles.
- **[Trace a failure without sending dialogue](#trace-a-failed-job)** · Use a support ID to find local log entries. Preview a support ZIP that excludes subtitle text and keys.

</details>

</details>

[How translation works](#how-a-subtitle-becomes-a-translation) · [Install SubNyx](#install)

## Live Review

**Watch the episode and fix a line as soon as you spot a mistake.** Open the video, choose the translation under **Subtitle to edit** and the original under **Compare with**. The player, original line and editable translation share one view.

[Watch or download the Live Review walkthrough (MP4)](https://github.com/nawaf-ao/subnyx-ai-subtitle-translator/releases/download/v0.21.0/Live-Review.mp4)

[![Watch SubNyx jump to a line, compare English and Arabic, edit the translation and save a copy](assets/nyx/subnyx-review.jpg)](https://github.com/nawaf-ao/subnyx-ai-subtitle-translator/releases/download/v0.21.0/Live-Review.mp4)

**Reviewing an episode.** The original screenshot below shows the earlier Nyx branding.

![The player at 06:45.750, cue 125 selected in the list, the English original and editable Arabic translation](assets/nyx/live-review.png)

**Try Live Review with a separate scene from Beacon.** Open [Beacon.mp4](examples/beacon/Beacon.mp4), choose [Beacon.ar.srt](examples/beacon/Beacon.ar.srt) to edit and [Beacon.en.srt](examples/beacon/Beacon.en.srt) to compare. Edit cue 2 and save a copy. To compare the sign’s position, play the scene with [Beacon.en.ass](examples/beacon/Beacon.en.ass) and then [Beacon.ar.ass](examples/beacon/Beacon.ar.ass). The video walkthrough is a separate release attachment named `Live-Review.mp4`.

### Video playback and track matching

Choose from embedded tracks and matching subtitles beside the video, or use **Add subtitle** to open a separate file. If one track splits a sentence into two lines, its cue numbers can drift away from the other track. SubNyx uses timing to pair the two sides. A dash means there is no reliable match. Check the track and timing before editing.

SubNyx can prepare a temporary playback copy locally when the browser needs one. ASS and SSA use libass to display styled text. Missing fonts can change how it looks. Overlapping SRT and WebVTT lines stack as plain text.

### Follow playback or jump to a line

With **Auto-scroll** on, the list follows the video and keeps the current cue in view. Click either side of a row to jump to that moment and pause. The screenshot shows cue **125** selected at **06:45.750**. Editing, searching or scrolling pauses automatic following so the line stays put. Turn Auto-scroll back on to follow playback again.

### Apply an edit and save a copy

Correct the translation and click **Apply edit**. The player shows the change immediately and SubNyx stores a local recovery draft. Replay the line or use **Undo** and **Redo**. Choose **Save subtitle** to write a separate `.reviewed` file, or **Save all edited** for several tracks. The original subtitle and video stay unchanged.

### Recover a review draft

Reopen the same video and track. If several local drafts match, check which version you want to restore. Compare any flagged lines from an older draft with the current original before confirming them. Your changes stay in a draft until you save a reviewed copy.

### Review two files without video

Open **Text only**, load the original and its translation, then filter by warning or search both sides. Expand a line to see nearby dialogue, speaker information and approved terms. This editor also lets you inspect the tags behind an ASS position or a ruby annotation. Recheck the rendered line after editing tags. [Review controls and shortcuts](docs/WEB_GUI_GUIDE.md)

### Fix repeated wording and check spelling

In **Text only**, choose selected cues, filtered results or all cues. Enter a replacement or load a JSON preset. Rules run from top to bottom. Choose **Preview changes**, inspect the matches, then **Apply preview**. Undo the whole group if needed. Save the rules as a preset for later episodes.

Check spelling locally on up to 100 cues at once. US English is bundled. For other languages, select a Hunspell `.aff` file beside its matching `.dic` and confirm the language. Load an approved glossary and enter a source cue ID to look for possible word forms.

## How a subtitle becomes a translation

In *Detective Conan* episode 1223, Ran realizes she left her phone in the room. Follow cue **312** from the English track to the saved Arabic subtitle.

![Ran’s line “Oh, no! I left my phone in the room!” becomes “أوه، لا! تركت هاتفي في الغرفة!” at the same time with the same ASS style.](assets/nyx/parse-en.svg)

The model gets Ran’s line, her speaker label and the ID `312`. SubNyx uses that ID to put the Arabic translation back into the same timed event with its original `DCMain` style. With **Smart** enabled, the request can also include nearby lines. Some cues need protected formatting markers.

<details>
<summary>See the exact model input for this line</summary>

The 0.20.3 prompt builder produced this item locally. The Arabic result in the diagram comes from the earlier episode translation. The request also includes instructions. [Read about prompt content](docs/TRANSLATION_PROMPT.md)

```json
[{"id": "312", "text": "Oh, no! I left my phone in the room!", "speaker": "RAN"}]
```

</details>

### What happens to a sign?

for example in this episode, character reads a letter aloud. Three subtitles sit on the page itself. Her spoken line appears at the bottom of the screen.

**Original English track**

![English track showing the company at the upper left, ATTORNEY beside the Japanese text and the angled blue name beneath the signature](assets/nyx/conan-letter-en.png)

**Arabic translation**

![Arabic track on the same frame with the company at the upper left, محامٍ beside the Japanese text and the blue name beneath the signature](assets/nyx/conan-letter-ar.png)

Look at **ATTORNEY** and **محامٍ**. The shorter Arabic word ends at the same point beside the Japanese text. The name below the signature keeps its blue color and tilt. SubNyx preserves each label’s position and style separately from the dialogue.

### How SubNyx protects subtitle formatting

SubNyx keeps file structure locally. For example, a WebVTT track can have cue identifiers, voice tags, styles and notes. The translator works on the dialogue. When a tag or line break must travel with a sentence, SubNyx can substitute a marker and check where it comes back. A missing marker is a formatting problem even if the words read well.

An ASS drawing can contain coordinates instead of words. SubNyx preserves the drawing and warns about mixed events that may still contain untranslated dialogue. Check the final result in a player with the intended fonts.

### Italics and other inline styles

Under **Advanced settings → Style and wording**, **Remove** is the fresh-install default for all languages. It clears safe inline bold, italics, underline and strikethrough in dialogue. **Keep** retains the formatting workflow. **Automatic** considers the target script and risky breaks inside words. These choices are independent of quality and Smart context. A base style can still be italic, and complex effects remain protected.

### Names, text direction and credits

Under **Style and wording**, choose how character names appear. Ask a compatible model to use parentheses or quotes, format only approved names locally or turn wrapping off. For right-to-left subtitles, check automatic ASS direction and punctuation in a player. New translations open with `Translated by SubNyx` for three seconds. Add a contributor for this job to put a name beneath it in the same cue. For example, `--translator-note-text "Alex"` adds `Contributor — Alex`. Only a direct CLI translation with `--translator-note off` hides the visible credit for that run.

ASS, SSA and WebVTT also carry a SubNyx identifier in a comment. SRT uses ordinary timed cues. An editor or format conversion can remove attribution. Earlier custom labels and saved off settings no longer control new exports.

In ASS/SSA, SubNyx sets only the new opening credit to 70% of the font size in the `Default` style. Shared styles stay unchanged. In WebVTT, the credit appears at 70% of the usual size in players that support cue styling. SRT credit styling is unchanged.

## How Smart context works

Open **Advanced settings → Context and memory → Context the translator sees**. In *Let This Grieving Soul Retire!* episode 15, Krai says “I didn’t know sand rabbits could get that big.” Two `Top` events intervene before Sitri replies, “Well, they are monsters.” To understand “they”, it helps to see the line three cues earlier, even when the reply starts a new batch.

| Setting | What can accompany a batch | Maximum simultaneous batches per file |
| --- | --- | ---: |
| **None** | No automatic neighbours or translation history. Explicit notes, glossary entries and speaker hints can still apply. | 4 |
| **Nearby lines** | Original dialogue up to three cue positions away on either side, with available speaker labels. Useful for short exchanges. | 2 |
| **Smart** | Nearby lines plus recent source lines paired with their accepted first-pass translations from this file. | 1 |
| **Full** | Smart plus a wider source window when space allows. Try it when a reply refers back several lines. | 1 |

Provider and job settings can lower these limits. Free takes dialogue only. DeepL has a separate Nearby option for adjacent source dialogue. Neither uses Smart history or cast instructions.

**How Smart fills a request.** The first batch has no earlier translations. As SubNyx accepts batches in order, it keeps recent pairs, favouring the latest occurrence of a repeated source line. These are working drafts. A human may still need to correct them.

1. SubNyx fits matching approved glossary terms first, then accounts for style, title and notes. Put essential facts first in **Notes for the translator** or a text file. Long notes may be shortened. If matching glossary terms alone overflow, increase **Context size limit** or reduce the batch size.
2. SubNyx reserves room for the most recent pair that fits, then adds nearby source cues, nearest first. At **200 tokens or less**, one nearby cue gets priority if it fits.
3. If you enabled summaries, up to three recent ones take priority over older pairs. Full tries one extra layer of source dialogue before older pairs and expands farther with any remaining room.

The context allowance starts at **800 estimated tokens per request** and can be set from 100 to 20,000. A large allowance can repeat a lot of text across requests. Check **What is sent → Transfer details** before starting, especially if you enabled the title, genre and plot from a nearby `.nfo` file.

The context usage report shows how much dialogue fit, including recent pairs that were left out. Check it before raising the limit.

### Give the translator the story behind the dialogue

A character calls someone “Captain” in the first scene. There may be no earlier dialogue to explain who that is. In **Translate → Advanced settings → Context and memory**, enter **One Piece** under **Show or movie name**. In **Notes for the translator**, you could write this.

> Luffy leads the Straw Hat Pirates. When the crew calls him “Captain”, they mean his rank aboard the ship. Keep the crew’s names consistent.

You supply these facts. Entering a title alone does not fetch a synopsis. Type the notes, load a text or Markdown file, or save recurring background under **Project context**. Put the most important details first. A compatible model can use them from the first batch, even with automatic dialogue history off.

### Read a synopsis from a local media file

If Kodi or Jellyfin already saved a `.nfo` file beside your video, turn on **Read title, genre and plot** to use that file. This option starts off. SubNyx reads the file locally. The selected details can then go to the translation service as context. Check **What is sent → Transfer details** before starting.

### Carry the story across batches

With **Smart** or **Full**, turn on **Running story summary** to let a supported model return a short recap alongside the translated batch. As the episode progresses, SubNyx can include up to three recent summaries if space allows. This works as translation proceeds. It adds tokens and a mistaken recap can influence later lines. Put confirmed facts in your notes.

## Keep a series consistent

In **Projects**, create a project or open a `.nyx-project` folder. Set the languages, defaults and shared context, then choose **Use in Workspace**. You can adjust the current job without changing the project defaults.

### Manage and recover a project

Duplicate a project before trying a different set of defaults. Archive a finished project to clear it from active work. If a project stops opening, use **Project Doctor** to check its files and databases. A valid backup can restore damaged settings, cast or glossary files. Keep a separate backup before moving a project.

### Cast lists and speaker labels

In **Names and cast → Project cast list**, enter names and aliases or load a cast JSON file. Use `unknown` when unsure. **Preview changes** shows additions and removals. **Apply to this project** replaces the saved list. For a single file, use **Context and memory → Cast list** or load JSON or CSV there.

![Smart context, the series title and three manually entered cast members for episode 15](assets/nyx/context-en.png)

*We entered Krai, Tino and Liz by hand for this file. Leave uncertain facts unknown.*

SubNyx can read speaker names from ASS and WebVTT. For SRT, enter only confirmed names under **Known speakers in this SRT**. SubNyx can separate a confirmed leading speaker label from the dialogue. In the phone scene, `RAN` tells us who spoke. Identifying the listener takes other evidence. Leave the SRT field blank to keep labels in the dialogue.

For [supported target languages](docs/PROJECT_CAST.md), a cast match can supply gender information about a named person or speaker. Unknown entries supply no gender hint. The optional scene list includes matching people who speak or are named in the batch or within two cues of it.

### Build a cast list from subtitles

Start with a local draft of recurring capitalized names. Check each candidate and combine aliases for the same person. Gender starts as unknown. If you request AI suggestions, first set a spending limit and review which subtitle evidence can leave your computer. Check the proposals yourself. Preview changes before replacing the project list.

### Who speaks and who is listening

Two dash-led lines in one cue can represent two speakers. SubNyx can tell a compatible model how many dialogue turns it found. For some English exchanges translated into Arabic, a form of address followed by a speaker change also provides a clue about the listener. A cast match alone cannot establish who is being addressed.

### Glossary, series memory and translation memory

When importing translation memory, check the project and language pairs in the preview. A two-column file uses the project’s source and single target. For multiple targets, include a `target_language` column for each row.

- **Terms → Glossary → Add entry**. Enter the source, preferred translation and language pair. Set **Approved** and save. A match guides the model and review checks. You can [limit an entry to a cue range](docs/SOURCE_EVIDENCE.md) when it only applies to one scene.
- **Glossary suggestions after the job**. **On this computer** finds recurring terms locally. **With AI** adds an analysis request per target. Supported models can also propose terms within translation batches for extra output tokens. Review proposals before approving them.
- **Check a spelling in context**. Open the original and translation in **Live Review → Text only**. Choose the matching glossary if several are listed. Check the examples and language codes, then edit and approve the spelling or reject the proposal. Select that glossary for a later job. Approval leaves the current subtitles unchanged.
- **Translation memory**. Approve a complete translation for reuse when the normalized source, language pair and local context match. A context-free entry remains a suggestion. For separate jobs across a season, enable **Series memory** and use the same show name to share cast, approved terms and memory locally. Glossary translations stay specific to each language pair.

### Choose where a term applies

A word can be a name in one scene and an ordinary noun in the next. Limit that translation to the relevant cue range in the glossary JSON. For a regional translation, check the language pair as well. Review aliases before approving entries that share a spelling.

Use project terminology to preview CSV, JSON or TMX imports and decide which conflicts to skip or replace. Only compatible glossary entries without aliases can be merged. The first selected translation wins, so check the order.

### Reuse a line or compare similar wording

A short reply can mean different things in two scenes. Automatic memory reuse requires an approved entry, matching normalized source, language pair and surrounding context. Within a scene SubNyx can also avoid translating an identical exchange twice when the relevant clues agree.

For a near match, inspect differences in numbers, capitalization or negation before copying. A search index speeds up lookups in a large local SQLite memory. Changing the source or languages of a saved entry leaves it available as a suggestion only.

### Share terminology across episodes

Use the same show name with **Series memory** enabled. Preview cast updates and import or export approved terms by language pair. For older terms with no language labels, choose the pair before copying them over. Existing approvals stay in place. A memory file selected for one job takes priority over series memory, and matching job glossary entries take precedence over shared terms.

### Check a season for inconsistencies

Use the local season term pass to collect recurring names and approve the spellings you want. After translation, run the consistency audit on the project to find missed terms or untranslated lines. Check the surrounding dialogue before applying corrections to separate copies.

Filter by file or wording. If two spellings are intentional, record an accepted variant or dismiss the warning. For an actual mistake, check the flagged cue. SubNyx verifies the audited files before writing a corrected copy.

## Fast, Balanced, Refined and Best quality

Start with **Translate → Quality → Balanced** for an episode. If you need a quick draft to spot missing dialogue after OCR, try **Fast**. The presets change how SubNyx groups dialogue, what a compatible AI translator sees and how SubNyx checks the draft.

| Preset | Tokens per batch¹ | Context | Local checks | When to use it |
| --- | ---: | --- | --- | --- |
| **Fast** | 1,500 | None | Relaxed | First read of a long file. Larger batches can cut the number of requests and repeated instructions. |
| **Balanced** | 900 | Smart | Normal | Everyday dialogue. A reply at the start of a batch can still draw on the question that came before it. |
| **Refined** | 600 | Smart | Professional | A closer pass before editing. SubNyx can ask for revisions to flagged cues and automatically keep revisions that pass its checks. Smaller batches and retries can cost more. |
| **Best quality (experimental)** | 600 | Smart | Professional | You want to judge a second opinion. After Refined, SubNyx saves the subtitle and sends selected higher-risk originals and drafts to an OpenRouter reviewer. |

¹ Approximate dialogue budget. Instructions, context and replies also count toward usage. The table shows preset defaults for models that accept instructions. Check the actual values when using a project or saved settings.

**How much should the reviewer read?** Best expands to every eligible cue if SubNyx cannot resolve the source language. **Quality checks → Full review** also selects every eligible cue. With Best you get one enhanced review of that set. With other presets you get a standard review. Both options require an OpenRouter key and can add charges even with a local translator. Choose a reviewer model or leave the field blank for the configured one. Open **Review** to accept or reject suggestions and save a separate copy. Extra review can still miss a change of speaker or a joke.

![English to Arabic with OpenRouter and Balanced selected](assets/nyx/quality-en.png)

### Batch size, scene boundaries and speed

Under **Advanced settings**, you can change batch size, context and check strictness independently. Switching presets keeps controls you edited.

- **Translator, speed and cost** → **Batches**. **By scene** splits at pauses you choose. For an interview with long pauses between short answers, try **Packed** to combine more dialogue while preserving breaks at long gaps. **Fixed size** ignores pauses. All three keep the original timings. Compare the batch plan and cost estimate before starting. Retries, repairs and extra targets can raise the total.
- **Quality checks**. Choose **Custom limits** under **Reading speed rules** to flag lines that exceed your character or reading-speed limits. The local checks use no provider tokens. For selective revisions you can also cap cue passes or authorize a separate reviewer. That cap covers selective revisions only.

Set simultaneous batches and the delay between requests separately from the number of files in progress. Smart and Full process batches in order within each file so they can use earlier translations.

### Limit the complete request

Set `--request-token-limit` to plan for instructions, context, dialogue, reply space and a safety margin together. Compare the resulting batch plan before translating. A per-request token limit does not cap the bill for the episode.

### Tone, formality and Arabic agreement

**Style and wording**. Choose Natural, Formal, Anime or Literal to guide phrasing. For English to Arabic on compatible AI translators, **Standard** uses context, **Smart check** can ask the model to recheck doubtful agreement, and **Strict** adds guidance per cue and defaults to masculine when human gender remains unresolved. Strict can add substantial input tokens.

## Check the translation before delivery

Start with missing text and damaged markup. Next filter on reading speed and long lines. Finally read across adjacent cues. A line can pass every structural check and still address the wrong person.

- **Readability** measures characters per second (CPS), characters per line (CPL) and line count. Adjust limits for the audience. A long line may need a better break or fewer words.
- **Consistency** helps you find a name written several ways across episodes. Check the speaker, approved glossary and context before applying a replacement to multiple lines.
- **Second opinions** can flag a weak draft or propose a correction that changes the meaning. Compare both with the source, accept or reject suggestions and save your decisions.
- **Delivery** can include a target subtitle, a bilingual copy and review reports. Use the cue CSV to locate individual warnings, HTML for reading and JSON for automation. Treat reports as private when they include subtitle text.

Set separate limits for line length, reading speed and duration. Check warnings for changed numbers, untranslated passages and lost dialogue turns. On eligible lines, reflow can move the break between words without changing the cue timing.

### Check Arabic dialogue in context

In an English-to-Arabic job, look at the speaker and the previous exchange before deciding whether a title, gender or dual form is wrong. A missing-name warning is a prompt to read the line. It leaves the draft unchanged.

The optional **Netflix Arabic** checks follow the public Arabic Timed Text Style Guide. They can flag long lines, punctuation and speaker formatting in dialogue. If enabled, shortening can request a more concise version of a long line. Check the meaning even when the replacement passes checks for names, numbers, negation and forms of address.

### Choose a reviewer or check an existing draft

For selective revisions, choose a reviewer and limit the number of cues it may check. A separate reviewer can receive both the source and the draft. For an existing translation, compare the two files in review and select flagged lines, a range or the full file. Check the destination, request limit and estimated tokens before authorizing online review. Accept or reject individual suggestions.

For existing drafts, review usage can carry over between sessions. Check the remaining request allowance and the estimated token budget. You can inspect past usage or recheck a stored reply without making a new paid request.

### Decide which suggestions to keep

When a reviewer moves words between adjacent cues, accepting only half the correction could repeat a phrase or drop it entirely. Review linked changes together. Pause the scene to compare the draft, suggestion and reason. You can leave uncertain lines for later, reopen the same files and save your accepted changes in a new subtitle.

To consult your own agent, copy a group of up to ten source and translated lines. Check where you are sending them. Paste the JSON reply back into SubNyx for validation before deciding what to keep.

## Start with a file or a season

1. In **Translate**, choose **Subtitle file**, **Subtitle inside a video** or **Folder of files**. Pick the source and select **Check**. For an episode, verify that the chosen track contains the full dialogue. A forced track may contain only signs.
2. Set the source and target languages. If a track is mislabeled, choose it explicitly. For picture subtitles, check local OCR and the language data first. A misread name can reach every later step.
3. Choose a translator and a quality preset. Inspect the batch plan and the information that may leave the computer. For a planning run, select **Only estimate the cost, don't translate**. To translate, clear that option and start after checking the destination and cost.
4. For a season, review the selected files, existing subtitles and skip reasons. Folder jobs always preserve existing files. Choose **Translate everything** to create new copies. Watch each episode in **Jobs**. Afterward open the output path SubNyx reports, especially if a numbered copy was needed.

### Choose a track and read picture subtitles

Set **From** before choosing a video track. **Auto** looks for a matching language label first, then considers unlabelled tracks. Choose the track number yourself if the label is wrong. For garbled text, compare the local encoding samples before translating.

For PGS or SUP, choose the language visible in the images. In **Live Review → With video**, select the picture track and choose **Run OCR**. Use **Next OCR issue** and **Inspect original bitmap** to check doubtful words. Fill blank cues, save the corrected SRT and use it as your translation source.

For difficult images SubNyx can retry with different contrast and layout settings. Choose the language printed on screen, including the correct Chinese script. Reuse saved OCR results for another translation, or use your corrected SRT to avoid repeating a recognition error.

### Folder filters and multilingual output

Choose whether to include subfolders and when to skip existing translations. After scanning, filter by status to see why SubNyx skipped an episode. Hiding a checked file keeps it selected. Return to **All statuses** to check the full selection.

Set **Files at a time** to 1–4. OCR, shared translation memory and some providers require sequential processing. Enter codes such as `fr, ja` in **More target languages**. Each language adds a translation pass and a separate file. Under **Style and wording**, show the original above each translation without extra provider requests.

### Protect existing subtitles

SubNyx normally writes a UTF-8 subtitle beside the source, using the target language in the filename. A text subtitle keeps its format. Picture subtitles and extracted mov_text use SRT. For folder jobs, look for a numbered copy if the planned filename is already taken. Check the path shown for each target before opening it.

## Choose a translation service

| If you want… | Choose | Check first |
| --- | --- | --- |
| A quick translation without a key | Free | Dialogue goes online to unofficial Google Translate and possibly MyMemory. Prompt instructions are unavailable. |
| Control of the model and its instructions | OpenAI, OpenRouter, Gemini or a compatible endpoint | The model, price, hosting route and optional fallback services. |
| A direct translation API | DeepL, Google Cloud, Azure or LibreTranslate | Supported language pair, account tier, limits and the route's current test status. |
| To use an existing agent session | Codex, Hermes or Claude Code | Sign-in, quota and what the agent service can receive. |
| To keep translation on the computer | Installed Argos pair or a local model server | Verify the endpoint and disable external backups, AI analysis and online review. Model installation may require internet access. |

### Check a provider before translating

In **Providers**, check language support and select the endpoint and model. Keep the key for this session or use the system credential vault where supported. A saved key, a successful connection and a past translation test answer different questions. The optional three-cue translation test sends a sample to the provider and can count against your quota.

For OpenRouter, check the hosting order and whether other hosts may take over. Where supported, raising reasoning effort can increase waiting time and billable usage. Verify prices again after changing the model.

### Compare translators and choose backups

Open a project and choose **Compare translators**. Pick a text subtitle, one target language and at least two configured providers. Review the estimate before confirming. Each provider receives the same first 3–20 cues and may charge for the sample. Rate the results and choose a project default.

Under **Translator, speed and cost**, list **Backup translators** separated by commas. A backup may receive dialogue if the primary service fails. **OpenRouter routing** controls which hosts serve the same model. Set a host order or prefer lower prices or faster replies.

### Estimate costs and see what leaves your computer

**A real estimate for 522 cues.** With English → Arabic, OpenRouter, Balanced and Smart, SubNyx estimated **35 first-pass batches** for episode 15 of *Let This Grieving Soul Retire!*. No price was supplied, so SubNyx left cost unknown. This screen was captured before dispatch. A different model, context, extra target or retry can change the total.

![Local estimate of 35 batches for 522 cues. Price is unknown and only estimate is checked.](assets/nyx/estimate-en.png)

Open **What is sent → Transfer details** for each target. Dialogue, IDs, formatting markers, selected metadata and relevant context may travel to the configured service. Review can send both the source and the draft. The video stays local. Compare reported usage after a run with the provider's billing records. [Provider readiness and limits](docs/PROVIDER_STATUS.md)

For custom pricing, enter separate rates per million input and output tokens. After translation, compare recorded usage with the estimate and the provider’s invoice. Missing usage can leave some costs unknown.

## When a job goes wrong

| What happened | What SubNyx does | What to check next |
| --- | --- | --- |
| The subtitle was saved with review incomplete | SubNyx kept the valid translation and accepted edits. The optional review stopped. | Open the saved file. If the reply was lost, check provider usage before requesting another review. |
| A finished file appears in the folder queue again | Short text can be hard to identify. Bilingual scans also need to match the original lines and cannot verify embedded tracks or image subtitles. | Check the saved file and deselect finished inputs before starting to avoid paying twice. |
| One translation is missing | Keeps valid answers where possible and targets the missing IDs. A failed batch can be split. | Check unresolved cues and retry counts. Repeated calls can cost money. |
| A service throttled requests | Supported routes respect retry delays and reduce concurrency. | Check quota and enabled backups before trying again. A backup can be another recipient. |
| The connection dropped after submission | The provider may still have processed the request. | Check provider activity before resending. A missing receipt does not establish a zero charge. |
| You stopped midway | Compatible checkpoints keep completed work per target. | Resume with the same input and settings. Preserve incompatible progress and check costs before starting fresh. |
| Translation completed but the destination was unavailable | A failed single-file job can have a verified recovery copy. | In **Jobs**, use **Find recovered copies** and **Save recovered copy** before **Retry**. Keep recovery files if verification fails. |
| A sentence sounds wrong | Local checks may flag it or leave it untouched. | Compare the source, OCR, speaker, terms, draft and saved text. Fix the line in review. Correct reusable project facts only if the evidence supports them. |

[Recovery and rollback](docs/ADVANCED_USAGE.md) · [Known limitations](KNOWN_LIMITATIONS.md) · [Diagnostics and support](docs/DIAGNOSTICS_AND_SUPPORT.md)

### When a reply skips a line

If a batch comes back with a gap, the remaining answers still carry their own IDs. SubNyx can keep valid answers, ask for the missing IDs and split a failing request into smaller groups. It also checks for unexpected IDs, damaged markers and stray model commentary. Inspect unresolved lines for original text that still needs translation.

Check the job’s retry counts. A network retry repeats a request, a validation retry asks for a usable answer and a split creates smaller requests. Any of them may affect the bill.

### Resume a season or retry selected files

After a restart, check completed files and recovery copies first. For an interrupted folder, use the earlier run ID and keep the same inputs and settings. SubNyx checks saved progress before continuing. If only a few episodes failed, select those files after resolving problems such as missing OCR data. Running a completed job again starts a separate translation.

### Job history, reports and benchmarks

While translation runs, open the job to preview the draft and check progress for each file. You can pause, continue or stop the job. Check which files finished before retrying just the failures.

For one input, the percentage counts accepted cues across all target languages. Retries do not count twice. It stays below 100% during quality checks and saving, and reaches 100% only after every output is saved with no unresolved cues. Folder jobs show file counts instead.

If the browser loses contact, choose **Reconnect** to check the same job. If the submission reply never arrived, open **Jobs** and look for the original before trying again. Dismissing the warning leaves the server job running if it already started. Sending the file again could cost you twice.

Search **Jobs** by filename or filter by status. Expand a job for its files and costs. Before translating, choose CSV, JSON or HTML reports where available under **Output files**. In a project, **Compare translators → Provider benchmark matrix** shows recorded requests, tokens and costs by provider. Unknown usage can still incur charges.

For a [private benchmark](docs/BENCHMARK.md) built from correction records, run `subnyx benchmark verify --data FOLDER` before comparing scores. Scoring uses cached judgments by default. A positive `--max-usd` allows paid OpenRouter requests.

## Install

Choose `SubNyx-0.22.0-Public-Source.zip` from [GitHub Releases](https://github.com/nawaf-ao/SubNyx-AI-Subtitle-Translator/releases/latest), compare its SHA-256 with `SHA256-DOWNLOADS.txt` on that page and extract it to a writable folder. Setup requires internet access for dependencies. [Upgrading? Back up first.](#upgrade-an-existing-python-installation)

**Windows** · Double-click `1 - Install SubNyx.cmd`. It installs dependencies and opens the local Web GUI. Later use `2 - Open SubNyx Web GUI.cmd` or `3 - Open SubNyx CLI Menu.cmd`. See the [Windows quick start](WINDOWS_QUICK_START.md).

**macOS and Linux** · Use CPython 3.11–3.13 with `venv`. On macOS with Homebrew, use `brew install python@3.12` and substitute `python3.12` for `python3` below. On Debian with a supported Python, install `python3-venv`. Run from the extracted folder.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade -c constraints/release.txt pip setuptools
python -m pip install -c constraints/release.txt ".[gui,ocr,agent]"
subnyx --version
subnyx-gui
```

For video and embedded tracks add FFmpeg and FFprobe. MKVToolNix is optional. PGS/SUP picture subtitles need Tesseract and the matching language data for local OCR to SRT. Windows full setup includes these tools and English OCR. See [native tools](docs/ADVANCED_USAGE.md#native-media-tools) and [platform limits](KNOWN_LIMITATIONS.md).

For Python packaging, choose `nyx_ai_translator-0.22.0-py3-none-any.whl` or the source distribution `nyx_ai_translator-0.22.0.tar.gz`. Install [the local wheel](docs/ADVANCED_USAGE.md#install-or-repair-a-local-wheel) in a virtual environment. Get the full ZIP for the Windows launchers.

### Upgrade an existing Python installation

The new commands `subnyx`, `subnyx-gui` and `subnyx-mcp` run alongside `nyx-translator`, `nyx-translator-gui` and `nyx-translator-mcp`. Existing launchers, profiles, projects and history stay in place. Keep the Python package name `nyx-ai-translator` and your existing folder names.

**Rolling back to 0.20.4?** The older reader may miss new SRT credits, especially after a move to another machine. Keep overwrite off, exclude completed files and preview the batch before sending anything. See [migration and rollback](docs/MIGRATION_V0.21.0.md) to avoid repeat charges.

Save drafts, stop SubNyx and privately back up your profile, projects, subtitles and progress. Keep the previous installer. Follow [upgrade, repair and rollback](docs/ADVANCED_USAGE.md#upgrade-an-existing-python-installation) and check saved preferences before resuming. See [legacy migration](docs/MIGRATION_V0.3.1.md) and [release notes](CHANGELOG.md).

### Settings, tools and support

In **Settings**, save defaults for future jobs. Adjust a single job in **Translate**. To move preferences, export to a new JSON file. It includes provider endpoints and models but excludes keys. Check storage sizes before clearing eligible caches.

Open **Help → Optional tools** to check media tools and download OCR languages before going offline. Under **Help → System check**, run diagnostics and review what the support ZIP will contain. Choose a destination and select **Export support bundle**. The ZIP excludes subtitle text and keys.

### Trace a failed job

Copy the support ID shown for the failed job to locate its events in local logs. Review the support bundle before sharing it. Keep translation reports separate because those can contain dialogue and file paths.

## Use SubNyx with an AI agent

Choose whether the agent manages the job or also translates the dialogue. With a signed-in Claude Code, Codex or Hermes session as translator, the agent takes small batches and returns answers by ID. SubNyx validates them and rebuilds the subtitle. The session uses the service’s quota and data policy.

Give the agent the **[SubNyx operating guide for AI agents](docs/AGENT_INTEGRATION.md)**. It covers the machine CLI, JSON options, all 23 MCP tools, cost and privacy checks, jobs, recovery and how to verify outputs. An agent can operate SubNyx even if a different service translates the dialogue.

> Inspect the subtitle tracks in this folder. Estimate an Arabic translation of the English dialogue. Show which episodes would be skipped, which services could receive text, uncertain charges and planned output files. Stop before sending dialogue or starting a translation.

For a terminal menu run `subnyx`. For machine-readable discovery use `subnyx agent capabilities`. See the [command reference](examples/COMMANDS.md), [agent skill](agent-skills/nyx-translate-subtitles/SKILL.md) and [schemas](nyx_ai_translator/agent/schemas).

### Reconnect to an automated job

Save the submission key and job ID. If the connection drops, query the job before submitting anything again. Use the same key only for an identical start request. For bulk edits, preview the matches and use the returned preview ID to apply the agreed change to a separate copy. [Agent commands and examples](docs/AGENT_INTEGRATION.md)

## More help

The Web GUI is the complete regular-user surface. Open **Help → All features** to find a control, see which commands offer it and learn which automatic reliability checks run in the background. The interface is available in English, Arabic, Persian, Indonesian, French, Vietnamese, Brazilian Portuguese, Danish, Spanish and Italian. The translator you select determines which subtitle languages it supports.

[Web GUI guide](docs/WEB_GUI_GUIDE.md) · [Advanced usage](docs/ADVANCED_USAGE.md) · [Release notes](CHANGELOG.md) · [Security](SECURITY.md) · [MIT license](LICENSE) · [Third-party notices](THIRD_PARTY_NOTICES.md)
