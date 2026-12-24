# SubNyx roadmap

## Phase 56 · Smart Context and Dynamic Glossary

**Glossary review is included in the 0.22.0 candidate. Automatic recall is on hold.**

In text review, compare a suggestion with the original and translated lines.
Check both languages, then edit and approve the spelling or reject it. Select
that glossary for a later translation. A decision leaves existing subtitles
unchanged and sends no translation request.

A future trial could compare Smart Context with a longer history, a relevant
earlier cue selected locally, and a short list of terms returned in the same
translation reply. The available records cannot establish how often a
missing example caused an unwanted change. Reminders can also repeat an early
mistake. Any trial should measure quality, extra tokens and resume behavior
across whole episodes, with no extra glossary requests or forced replacements.

## Phase 44 · Ten interface languages

Both language groups are combined in Phase 44 alongside English and Arabic. Changing the
interface language must leave subtitle languages, provider settings, prompts
and saved jobs unchanged. Use the existing local catalogs so switching the
interface never makes a translation request.

| Group | Additional interface choices |
| --- | --- |
| First group | Persian (Farsi) (`fa`), Indonesian (`id`), French (`fr`), Vietnamese (`vi`) |
| Second group | Brazilian Portuguese (`pt-BR`), Danish (`da`), Spanish (`es`), Italian (`it`) |

For all ten languages, check catalog keys and placeholders against English, fallback
for missing strings, and persistence after restart. Review the translated
picker, job progress, cost warnings, errors and subtitle editor in narrow
and wide windows. Check right-to-left layout for Persian and Arabic with
mixed-direction paths, amounts and timestamps. Verify that switching back
to English restores left-to-right layout without changing any subtitle or preview bytes.

## Phase 43 · Inline formatting for dialogue

Use the inline emphasis setting under **Advanced → Style and wording**.
SubNyx remembers the choice across restarts. Fast, Balanced, Refined, Best
and Smart context must all respect it.

| Choice | Behavior for each subtitle target |
| --- | --- |
| **Remove (default)** | Remove inline emphasis from dialogue in every language before translation. |
| **Keep** | Preserve inline emphasis in any language using the existing formatting workflow. |
| **Automatic** | Remove inline emphasis for right-to-left scripts and any other writing system where it could disrupt text shaping or spacing. Keep it where safe. |

In **Automatic**, use the target language and script to decide before
translation. Include left-to-right scripts where tests show that emphasis
can break joined letters or syllables. In Automatic mode, drop emphasis
that would separate a base letter from its combining marks or split a
joined character. Use local checks without an extra translation pass.

Inline emphasis covers bold, italics, underline and strikethrough. When
removing it, send the dialogue without those tags or instructions to restore
them. Skip checks and retries for deliberately removed emphasis. Preserve
base styles, fonts, colours, positioning, timing and line breaks. Leave signs,
drawings, karaoke and special effects intact. Preserve mixed formatting when
the emphasis cannot be separated safely.

### Acceptance checks

1. With no saved preference, verify that **Remove** is selected in every
   quality mode. Confirm all three choices persist across restarts and changes
   to quality, Smart context and interface language. Honour explicit settings
   in saved jobs and existing CLI options.
2. Test one job with Arabic, Persian and French targets. Verify that the
   default removes emphasis for all three and **Keep** preserves it for all
   three. **Automatic** should remove emphasis for Arabic and Persian written
   in Arabic script and keep safe whole-word emphasis in French and
   Latin-script Arabic (`ar-Latn`).
3. Test **Automatic** with a formatting boundary inside a Devanagari
   conjunct and between a Vietnamese vowel and a combining tone mark.
   Verify that the characters stay intact. Include safe whole-word emphasis
   as a control to distinguish risky boundaries from ordinary formatting.
4. Use synthetic ASS, SSA, SRT and WebVTT samples to inspect outgoing requests
   and saved subtitles. Check word spacing, mixed tags, signs and effects,
   and confirm that cleanup adds no provider calls.
