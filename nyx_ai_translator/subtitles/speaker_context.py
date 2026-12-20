"""Opt-in conversion of confirmed SRT speaker labels into source metadata."""

import re
import unicodedata
from nyx_ai_translator.models import SubtitleDocument


def confirmed_names(value: str) -> set[str]:
    if not isinstance(value, str) or len(value) > 2048:
        raise ValueError("Confirmed speaker names must be a short comma-separated list")
    names = [v.strip() for v in value.split(",") if v.strip()]
    if len(names) > 64 or any(
        len(v) > 64
        or not any(c.isalpha() for c in v)
        or any(
            not (c.isalpha() or unicodedata.category(c).startswith("M") or c in " -'’.")
            for c in v
        )
        for v in names
    ):
        raise ValueError(
            "Use up to 64 speaker names containing letters, spaces or name punctuation"
        )
    return {v.casefold() for v in names}


def apply_speaker_context(doc: SubtitleDocument, value: str) -> int:
    names = confirmed_names(value)
    if not names or doc.format != "srt":
        return 0
    count = 0
    for u in doc.units:
        m = re.match(r"^\[([^\[\]\r\n]{1,64})\][ \t]*", u.text)
        if not m or m[1].casefold() not in names:
            continue
        body = u.text[m.end() :]
        # Do not drop a whole cue, consume a protected break, or mistakenly
        # attribute a second speaker, a caption or a song to the first person.
        visible = re.sub(r"<[^>]*>", "", body)
        if (
            not any(c.isalnum() for c in visible)
            or any(c in body for c in "[]♪♫")
            or re.search(r"(?:^|\n|<ASS_BREAK_\d+>)(?:<[^>]+>)*\s*[-–—]", body)
            or re.search(r"<ASS_BREAK_\d+>(?:<[^>]+>)*\s*[^:<>]{1,64}:", body)
            or body.startswith("<ASS_BREAK_")
        ):
            continue
        u.text = body
        u.tags["__speaker__"] = m[1]
        count += 1
    return count
