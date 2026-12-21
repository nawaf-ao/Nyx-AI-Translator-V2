# What SubNyx asks a translation model to do

SubNyx sends one editable text value per subtitle cue. It asks for concise, idiomatic subtitles that preserve meaning, names, relationships, tone and who is speaking to whom. A neighboring line can clarify an unfinished sentence. The instructions avoid prescribing dialogue from a particular scene or genre. Your selected style and approved terms still apply.

Each translation must match its original cue ID. Most prompts request a JSON array, even for a single cue. Some routes and connected agents use a JSON object keyed by cue ID. Neighboring source cues, when enabled, provide context only. They must never replace a name in the current line. SubNyx supplies speaker labels, glossary terms and context separately from the instructions.

SubNyx adds instructions when they matter:

- For ordinary dialogue with mid-sentence cosmetic spans, translate the whole sentence first. Prompt-capable providers identify the emphasized target phrases in the same reply. SubNyx applies only unambiguous matches and logs omitted styling instead of translating fragments. Direct MT receives the plain sentence, not styling instructions. Signs, positioning, effects, uncertain mixed markup and whole-line styles retain their existing protected path.
- For other protected markup, keep each marker in its own cue and in order. Break between complete target words.
- Character names and nicknames default to parentheses, like (Name), in every target language on prompt-capable routes. The model writes the parentheses itself; SubNyx sends no private name markers. A reply with an unbalanced bracket is asked again once and then kept with a warning; a leftover internal marker such as ⟦…⟧ is never saved. The direct MT default is off; a saved or per-job explicit Off stays off. This does not change existing subtitle files.
- With source set to **Auto**, detect the language of each cue; the target is still explicit.
- For **Arabic**, use Modern Standard Arabic unless dialect is requested, write personal and place names consistently, and distinguish the speaker from the listener. The ordinary prompt does not enable a per-cue gender contract. Optional English-to-Arabic gender modes have separate rules.
- A scoped glossary, an explicit listener hint, or a targeted repair adds its own instructions only when applicable. The bilingual reviewer is separate: a proposed correction is not proof that the first draft was wrong.

Direct machine-translation services do not read an LLM system prompt. You can keep existing subtitles. If SubNyx stops an older job because its checkpoint uses a previous translation policy, it preserves the checkpoint. Starting a new job without resume can incur charges. Approved translation memory is separate from automated progress.
