"""Deterministic speaker/addressee check for English→Arabic drafts (Phase 23 R6).

Checks for:

* ``title-gender``: an English title or polite vocative (Mr./Ms./Mrs./Miss,
  sir/ma'am) rendered with the opposite Arabic gender;
* ``vocative-gender``: a cue addressed to a person of known gender (title or
  approved cast) whose Arabic uses an explicit second-person form of the other
  gender;
* ``dual-without-two``: apparent Arabic second-person dual when the same
  English cue explicitly addresses three or more listeners;
* ``name-dropped``: a name in the source with no Arabic rendering in the draft
  (approved term, or a consonant-skeleton match of the name);
* ``reply-address``: the existing reply-evidence contradiction.

Speaker labels and phonetic matching alone give tentative local notes. Only
review reasons can select a cue for the model. Neither rewrites the draft locally.
"""

from __future__ import annotations

import json
import re
import unicodedata
from difflib import SequenceMatcher
from typing import Any, Iterable, Literal

from nyx_ai_translator.languages import normalize_language, target_is_arabic
from nyx_ai_translator.models import TranslationUnit
from nyx_ai_translator.pipeline.cue_evidence import CAST, REPLY, SCENE_TERMS, SPEAKER

RULES = ("title-gender", "vocative-gender", "dual-without-two", "name-dropped", "reply-address")
_Scope = Literal["all", "review", "local"]

_FEMALE_TITLE = re.compile(r"\b(?:Ms|Mrs|Miss|Madam|Madame|Mme|Lady)\b\.?", re.I)
_MALE_TITLE = re.compile(r"\b(?:Mr|Mister|Sir|Lord)\b\.?")
_MAAM = re.compile(r"\bma['’]am\b", re.I)
_SIR = re.compile(r"(?:^|,\s*|\b(?:yes|no|thank you|thanks),?\s*)sir\b[.!?,]?", re.I)
_TWO = re.compile(r"\b(?:both|two|2|pair|couple|twins?|either|neither|duo)\b", re.I)
_QUOTE = re.compile(r"""["“”«»‘]|(?<!\w)'""")
_COUNT = r"(?:three|four|five|six|seven|eight|nine|ten|[3-9]|[1-9][0-9]+)"
_GROUP = re.compile(rf"(?:you {_COUNT}|(?:the|all|all the) {_COUNT} of you)", re.I)

_AR_MALE_TITLE = re.compile(r"(?:^|\s|[،,«\"(])(?:يا\s+)?(?:ال)?سيد(?:ي)?(?=$|\s|[،,.!؟?»\")])")
_AR_FEMALE_TITLE = re.compile(r"(?:^|\s|[،,«\"(])(?:يا\s+)?(?:ال)?(?:سيدة|سيدتي|آنسة|الآنسة|مدام)(?=$|\s|[،,.!؟?»\")])")
_AR_DUAL_2 = re.compile(r"(?:^|\s)(?:أنتما|\w{2,}كما|\w{2,}تما)(?=$|\s|[،,.!؟?])")
_AR_FEM_2 = re.compile(r"أنتِ|\w+كِ(?=$|\s|[،,.!؟?])|\w{2,}تِ(?:ه|ها|هم|ني|نا)?(?=$|\s|[،,.!؟?])|(?:^|\s)ت\w{2,}ين(?=$|\s|[،,.!؟?])")
_AR_MASC_2 = re.compile(r"أنتَ|\w+كَ(?=$|\s|[،,.!؟?])|\w{2,}تَ(?:ه|ها|هم|ني|نا)?(?=$|\s|[،,.!؟?])")

_NAME = re.compile(r"(?<![\w'’])([A-Z][a-z]{2,}(?:[-'’][A-Z]?[a-z]+)?)(?![\w'’])")
# Capitalized words that are not personal names or are normally translated.
_NOT_NAMES = frozenset("""
i i'm i'll i've i'd ok okay oh hey hi hello yes yeah no nope well wait come look please thank thanks sorry
good great fine sure right what why how who when where which this that these those there here then now
the and but or so if just even still also really maybe let let's don't can't won't it's that's what's
god lord jesus christ heaven hell mom mommy mum dad daddy papa mama sir madam ma'am mister miss missus
doctor doc captain detective inspector officer chief professor sergeant lieutenant agent boss master
brother sister uncle aunt auntie grandpa grandma grandmother grandfather father mother son daughter
king queen prince princess lady emperor majesty highness sensei senpai sama kun chan san
monday tuesday wednesday thursday friday saturday sunday january february march april may june july
august september october november december christmas easter halloween new year
english japanese arabic french german spanish chinese korean american british earth internet tv
""".split())


_LATIN = [("sch", "S"), ("sh", "S"), ("ch", "S"), ("th", "T"), ("kh", "K"), ("gh", "J"), ("ph", "F"), ("ck", "K"),
          ("qu", "K")]
_LATIN_SINGLE = {"b": "B", "p": "B", "t": "T", "d": "D", "s": "S", "c": "K", "z": "Z", "x": "KS", "j": "J",
                 "g": "J", "k": "K", "q": "K", "h": "H", "r": "R", "l": "L", "m": "M", "n": "N", "f": "F", "v": "F",
                 "w": "", "y": "", "a": "", "e": "", "i": "", "o": "", "u": ""}
_ARABIC = {"ب": "B", "پ": "B", "ت": "T", "ط": "T", "ث": "T", "د": "D", "ض": "D", "ذ": "D", "ز": "Z", "ظ": "Z",
           "س": "S", "ص": "S", "ش": "S", "ج": "J", "غ": "J", "ق": "K", "ك": "K", "خ": "K", "ح": "H", "ه": "H",
           "ر": "R", "ل": "L", "م": "M", "ن": "N", "ف": "F", "ڤ": "F", "چ": "S", "گ": "J"}
_PROCLITICS = ("وال", "فال", "بال", "كال", "لل", "ال", "و", "ف", "ب", "ل", "ك")


def _visible(text: str) -> str:
    text = re.sub(r"<[^>]*>|\{[^}]*\}", " ", text or "").replace("\\N", " ")
    return " ".join("".join(c for c in unicodedata.normalize("NFC", text) if unicodedata.category(c) != "Cf").split())


def _bare(text: str, *, keep: str = "") -> str:
    return "".join(c for c in text if c == keep or unicodedata.category(c) != "Mn")


def latin_skeleton(name: str) -> str:
    word = name.casefold().replace("'", "").replace("’", "").replace("-", "")
    out = []
    i = 0
    while i < len(word):
        for pair, value in _LATIN:
            if word.startswith(pair, i):
                out.append(value)
                i += len(pair)
                break
        else:
            out.append(_LATIN_SINGLE.get(word[i], ""))
            i += 1
    return re.sub(r"(.)\1+", r"\1", "".join(out))


def arabic_skeleton(word: str) -> str:
    return re.sub(r"(.)\1+", r"\1", "".join(_ARABIC.get(c, "") for c in _bare(word)))


def _arabic_words(text: str) -> list[str]:
    words: list[str] = []
    for word in re.findall(r"[؀-ۿ]+", _bare(text)):
        stem = word
        for prefix in _PROCLITICS:
            if stem.startswith(prefix) and len(stem) - len(prefix) >= 2:
                stem = stem[len(prefix):]
                break
        words.extend({word, stem})
    return words


def name_rendered(name: str, translation: str, approved: Iterable[str] = ()) -> bool:
    """True when the draft carries the name: Latin as is, an approved form, or a matching skeleton."""
    if re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", translation, re.I):
        return True
    bare = _bare(translation)
    if any(_bare(form) and _bare(form) in bare for form in approved):
        return True
    target = latin_skeleton(name)
    if len(target) < 2:
        return True  # too short to judge
    for word in _arabic_words(translation):
        skeleton = arabic_skeleton(word)
        if not skeleton:
            continue
        if target in skeleton or skeleton == target or SequenceMatcher(None, target, skeleton).ratio() >= 0.75:
            return True
    return False


def source_names(text: str, known: set[str]) -> list[str]:
    """Known personal names (speaker labels, approved cast, glossary names) mentioned in an English cue.

    Unknown capitalized words are not treated as names: on the Phase 23
    benchmark that heuristic flagged song lyrics, episode titles and
    exclamations, and its few hits were accidental.
    """
    names = []
    for match in _NAME.finditer(text):
        word = match.group(1)
        key = word.casefold()
        if key in known and key not in _NOT_NAMES:
            names.append(word)
    return list(dict.fromkeys(names))


def _addresses_group(text: str) -> bool:
    """Require one standalone counted vocative. A dual elsewhere may refer to a different pair."""
    if _QUOTE.search(text) or _TWO.search(text) or len(re.findall(r"\byou\b", text, re.I)) != 1:
        return False
    line = text.rstrip(".!?")
    if re.search(r"[.!?…:;—–-]|,\s*\d", line) or line.count(",") > 1:
        return False
    return any(_GROUP.fullmatch(part.strip()) for part in line.split(","))


def _addressee_gender(text: str, cast: dict[str, Any] | None) -> str | None:
    """Gender of the person addressed when the cue states it (title vocative or approved cast vocative)."""
    from nyx_ai_translator.pipeline.listener import standalone_vocative

    if _QUOTE.search(text):
        return None
    evidence = []
    titled_name = ""
    for title in re.finditer(r"\b(?:(?:Ms|Mrs|Miss|Madam|Madame|Mme|Lady|Mr|Mister)\.?\s+[A-Z][\w'’-]*"
                             r"|(?i:ma['’]am|sir|madam))\b", text):
        if not standalone_vocative(text, title):
            return None
        titled_name = title[0].split()[-1]
        evidence.append("female" if _FEMALE_TITLE.match(title[0]) or _MAAM.match(title[0]) else "male")
    for person in (cast or {}).get("named_people", []) or []:
        # Project/series cast binding stores [name, gender]; older fixtures use {"name", "gender"}.
        name, gender = ((str(person.get("name") or ""), str(person.get("gender") or "")) if isinstance(person, dict)
                        else (str(person[0]), str(person[1])) if isinstance(person, (list, tuple)) and len(person) >= 2
                        else ("", ""))
        if name and gender in {"female", "male"}:
            if name == titled_name and gender != evidence[0]:
                return None
            for match in re.finditer(r"(?<!\w)" + re.escape(name) + r"(?!\w)", text):
                if standalone_vocative(text, match):
                    evidence.append(gender)
    return evidence[0] if len(evidence) == 1 else None


def _name_issues(text: str, draft: str, known_names: set[str] | None, approved: dict[str, str],
                 scope: _Scope) -> list[str]:
    known = {n.casefold() for n in known_names or ()}
    if scope != "local":
        known |= {k.casefold() for k in approved if re.fullmatch(r"[A-Z][\w'’-]+", k)}
    issues = []
    for name in source_names(text, known):
        forms = [v for k, v in approved.items() if k.casefold() == name.casefold() and v.strip()]
        # A speaker label can also be an ordinary word. Without an approved
        # form, a missed transliteration match is only a hint for a human.
        if (scope == "review" and not forms) or (scope == "local" and forms):
            continue
        if not name_rendered(name, draft, forms):
            if scope == "local":
                return ["A word matches a speaker label. Check whether it refers to a person and how the name is rendered."]
            issues.append(f"name-dropped: the source names {name}, but the Arabic does not render the name")
    return issues


def cue_issues(
    source: str,
    translation: str,
    *,
    neighbors: Iterable[str] = (),
    known_names: set[str] | None = None,
    approved_terms: dict[str, str] | None = None,
    cast: dict[str, Any] | None = None,
    reply_evidence: dict[str, Any] | None = None,
    scope: _Scope = "all",
) -> list[str]:
    """Reasons this cue's Arabic draft may misplace who speaks, who is addressed, or a name."""
    text, draft = _visible(source), _visible(translation)
    if not text or not draft:
        return []
    names = _name_issues(text, draft, known_names, approved_terms or {}, scope)
    if scope == "local":
        return names
    # Retain fathatan before or after the final alif so an accusative ending
    # cannot become a dual suffix when the other vowel marks are removed.
    dual_text = _bare(draft, keep="\u064b")
    bare = dual_text.replace("\u064b", "")
    issues: list[str] = []
    female_title = bool(_FEMALE_TITLE.search(text) or _MAAM.search(text))
    male_title = bool(re.search(r"\b(?:Mr|Mister)\b\.?\s+[A-Z]", text) or _SIR.search(text))
    if female_title and not male_title and _AR_MALE_TITLE.search(bare) and not _AR_FEMALE_TITLE.search(bare):
        issues.append("title-gender: the source addresses or names a woman (Ms./Mrs./Miss/ma'am) but the Arabic title is masculine")
    if male_title and not female_title and _AR_FEMALE_TITLE.search(bare) and not _AR_MALE_TITLE.search(bare):
        issues.append("title-gender: the source addresses or names a man (Mr./sir) but the Arabic title is feminine")
    addressee = _addressee_gender(text, cast)
    if addressee == "male" and _AR_FEM_2.search(draft):
        issues.append("vocative-gender: the cue addresses a man but the Arabic uses a feminine second-person form")
    if addressee == "female" and _AR_MASC_2.search(draft):
        issues.append("vocative-gender: the cue addresses a woman but the Arabic uses a masculine second-person form")
    if _AR_DUAL_2.search(dual_text) and _addresses_group(text):
        issues.append("dual-without-two: this cue addresses three or more listeners but the Arabic appears to address two")
    issues.extend(names)
    if reply_evidence:
        from nyx_ai_translator.pipeline.listener import contradictory_address
        if contradictory_address(reply_evidence, translation):
            issues.append("reply-address: the reply's Arabic agreement contradicts the listener's explicit source title")
    return issues


def known_names_from(units: Iterable[TranslationUnit]) -> set[str]:
    """Speaker labels used in the document, as names (``RAN`` → ``ran``)."""
    names = set()
    for unit in units:
        speaker = str(unit.tags.get(SPEAKER.tag) or "").strip()
        if 2 < len(speaker) <= 24 and re.fullmatch(r"[A-Za-z][A-Za-z'’-]*", speaker):
            if speaker.casefold() not in _NOT_NAMES:
                names.add(speaker.casefold())
    return names


def address_issues(
    units: list[TranslationUnit],
    translations: dict[str, str],
    *,
    source_language: str | None,
    target_language: str,
    glossary: dict[str, str] | None = None,
    scope: _Scope = "all",
) -> dict[str, list[str]]:
    """English→Arabic diagnostics (all), model review reasons or local-only notes."""
    source = normalize_language(source_language or "").casefold().split("-")[0]
    if source != "en" or not target_is_arabic(target_language):
        return {}
    known = known_names_from(units)
    if scope == "local" and not known:
        return {}
    found: dict[str, list[str]] = {}
    for unit in units:
        translation = translations.get(unit.id, "")
        if not translation:
            continue
        try:
            cast = json.loads(unit.tags.get(CAST.tag) or "null")
            reply = json.loads(unit.tags.get(REPLY.tag) or "null")
            scene = json.loads(unit.tags.get(SCENE_TERMS.tag) or "{}")
        except (TypeError, json.JSONDecodeError):
            cast, reply, scene = None, None, {}
        terms = {**(glossary or {}), **(scene if isinstance(scene, dict) else {})}
        issues = cue_issues(unit.text, translation, known_names=known,
                            approved_terms=terms, cast=cast, reply_evidence=reply, scope=scope)
        if issues:
            found[unit.id] = issues
    return found
