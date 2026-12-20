"""Narrow source-grounded evidence for English replies rendered in Arabic."""
from __future__ import annotations

import re
import unicodedata

from nyx_ai_translator.languages import normalize_language
from nyx_ai_translator.pipeline.cue_evidence import speaker_label

TAG = "__reply_evidence__"
_TITLE = re.compile(r"\b(Ms\.|Mrs\.|Miss|Mr\.)\s+([A-Z][^\W\d_]*(?:[-’'][^\W\d_]+)*)\b")
_REPLY = re.compile(r"^(?:(?:so[, ]+)?(?:you mean|do you mean)\b|you(?:['’]re| are) (?:right|wrong)\s*[.!?…]*$)", re.I)
_EXCLUDED = {"sign", "credits", "narrator", "voice", "all", "man", "woman", "boy", "girl", "guard", "shopkeeper", "villager", "child", "children"}
_DIRECT_NAME = re.compile(r"^[^\W\d_]+(?:[-’'][^\W\d_]+)*$", re.UNICODE)

def _text(unit):
    return " ".join(re.sub(r"<ASS_BREAK_\d+>|\\[Nn]", " ", unit.text).split())

def _seconds(s):
    m = re.fullmatch(r"(\d+):(\d\d):(\d\d)[.,](\d{1,3})", s)
    if m:
        return 3600*int(m[1])+60*int(m[2])+int(m[3])+int(m[4])/10**len(m[4])

def _name(unit):
    s = speaker_label(unit.tags.get("__speaker__", ""))
    return s.casefold() if 0<len(s)<=48 and _DIRECT_NAME.fullmatch(s) and s.casefold() not in _EXCLUDED else ""

def standalone_vocative(text: str, match: re.Match[str]) -> bool:
    before, after = text[:match.start()].rstrip(), text[match.end():].strip()
    return (not before and after.startswith(",")
            or before.endswith(",") and after in (".", "!", "?", ""))


def listener_evidence(units, source, target):
    """Use names to *join* explicit evidence, never as gender evidence themselves."""
    if not (source and target and normalize_language(source).split("-")[0].lower()=="en"
            and normalize_language(target).split("-")[0].lower()=="ar"):
        return {}
    facts = {}
    names = {_name(u) for u in units} - {""}
    if not names:
        return {}
    for u in units:
        txt = _text(u)
        for m in _TITLE.finditer(txt):
            name = m[2].casefold()
            if name not in names:
                continue
            # Require a standalone vocative to establish the fact. Contrary
            # mentions still disqualify a label, including honorific corrections.
            direct = standalone_vocative(txt, m)
            gender = "m" if m[1]=="Mr." else "f"
            entry = facts.setdefault(name, {})
            if gender not in entry or direct and entry[gender] is None:
                entry[gender] = (m[0], u.id) if direct else None
    result = {}
    for prev, cur in zip(units, units[1:]):
        a, b = _name(prev), _name(cur)
        if not a or not b or a==b or len(facts.get(a,{}))!=1:
            continue
        fact = next(iter(facts[a].values()))
        if not fact or not _REPLY.match(_text(cur)):
            continue
        prior = _text(prev)
        named = re.match(r"^([^\W\d_]+(?:[-’'][^\W\d_]+)*),\s", prior)
        if named and named[1].casefold() in names and named[1].casefold()!=b:
            continue
        addressed = bool(named and named[1].casefold()==b)
        start, end = _seconds(cur.tags.get("__start__", "")), _seconds(prev.tags.get("__end__", ""))
        if start is None or end is None or not 0<=start-end<=(18 if addressed else 2):
            continue
        # Do not bind a group, an explicitly named different listener, or a quotation.
        line = _text(cur)
        if re.search(r'\b(?:you (?:all|two|both|guys)|all of you)\b|["“”]',line,re.I):
            continue
        if "," in re.sub(r"^so,\s*", "", line, flags=re.I):
            continue
        result[cur.id] = {"previous_speaker": speaker_label(prev.tags["__speaker__"]), "turn":prev.id,
                          "source_title":fact[0], "title_cue":fact[1],
                          "link":"named you" if addressed else "apparent reply"}
    return result

def contradictory_address(evidence, draft):
    """Only unambiguous Arabic forms of the supported *second-person reply*, never bare أنت."""
    if not evidence:
        return False
    t = re.sub(r"<[^>]*>|[^\S\n]+"," ",draft)
    t = "".join(c for c in unicodedata.normalize("NFC", t) if unicodedata.category(c) != "Cf").strip()
    male_title = evidence["source_title"].startswith("Mr.")
    if re.match(r"^أنت" + ("ِ" if male_title else "َ") + r"(?:\s|$)", t):
        return True
    t = "".join(c for c in t if unicodedata.category(c) != "Mn")
    if male_title:
        return bool(re.match(r"^(?:(?:هل |أ)?(?:تقصدين|تعنين)\b|(?:أنت |نعم، أنت )?محقة\b)",t))
    return bool(re.match(r"^(?:(?:هل |أ)?(?:تقصد|تعني)\b|(?:أنت |نعم، أنت )?محق\b)",t))
