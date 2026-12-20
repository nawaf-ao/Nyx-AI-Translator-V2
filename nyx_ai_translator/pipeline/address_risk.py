"""Addressee risk (Phase 24 Gate 5): which cues' Arabic form depends on who is spoken to.

A cue is *risky* when its Arabic form depends on who is spoken to and the cue itself does not say:
second-person "you", an imperative, a vocative name, or a short reply right after another speaker,
with no title (Mr./Ms./sir/ma'am) that already fixes the addressee. Best review uses this to choose
the cues it checks. (The Gate 5 "addressee notes" option was measured worse and removed by the owner
on 2026-12-05.)
"""

from __future__ import annotations

import re

from nyx_ai_translator.models import TranslationUnit
from nyx_ai_translator.pipeline.cue_evidence import SPEAKER

YOU_RE = re.compile(r"\b(?:you|your|yours|yourself|yourselves|ya|y'all)\b", re.I)
IMPERATIVE_RE = re.compile(
    r"^(?:[-–—]\s*)?(?:(?:oh|hey|now|okay|ok|well|so|please),?\s+)?(?:don't|do|go|come|get|give|take|tell|look|"
    r"listen|stop|wait|let|leave|stay|run|help|hold|keep|try|bring|put|show|sit|stand|calm|shut|move|follow|"
    r"forget|remember|hurry|watch|be|make|call|open|close|eat|drink|hang|answer|say|think|trust|believe|"
    r"promise|forgive|step|drop|grab|hand|turn|pick|send|meet|find|kill|save|relax|breathe|focus|go)\b",
    re.I)
VOCATIVE_RE = re.compile(r"^(?:[-–—]\s*)?(?:hey,?\s+)?[A-Z][a-z]+(?:\s[A-Z][a-z]+)?,|,\s*[A-Z][a-z]+[.!?]*$")
EXPLICIT_ADDRESSEE_RE = re.compile(r"\b(?:Mr|Mrs|Ms|Miss|Mister|Madam|ma['’]am|sir|ladies|gentlemen|guys|"
                                   r"boys|girls|everyone|everybody|both of you|you two|you all|all of you)\b", re.I)
PLACEHOLDER_RE = re.compile(r"<(?:TAG|ASS_BREAK|INLINE_TAG|NYX_LITERAL)_\d+>|\{[^{}]*\}")


def _plain(text: str) -> str:
    return " ".join(PLACEHOLDER_RE.sub(" ", text or "").split())


def is_risky(unit: TranslationUnit, previous: TranslationUnit | None = None) -> bool:
    text = _plain(unit.text)
    if not text or EXPLICIT_ADDRESSEE_RE.search(text):
        return False
    if YOU_RE.search(text) or IMPERATIVE_RE.search(text) or VOCATIVE_RE.search(text):
        return True
    speaker, before = unit.tags.get(SPEAKER.tag, ""), (previous.tags.get(SPEAKER.tag, "") if previous else "")
    return bool(speaker and before and speaker != before and len(text.split()) <= 4)
