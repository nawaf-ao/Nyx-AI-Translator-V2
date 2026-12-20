"""Local layout preferences; never synthesize punctuation or translate text."""

from bisect import bisect_left
import re
import unicodedata


_CJK = re.compile(r"[\u3041-\u30fa\u3400-\u9fff\uac00-\ud7a3]")
_INLINE = re.compile(r"<(?:TAG|INLINE_TAG)_\d+>|\{[^{}]*\}|</?[ibus]>")


def cjk_gaps(text: str) -> list[int]:
    """Only adjacent CJK letters, never a combining mark or part of a number."""
    return [i for i in range(1, len(text))
            if _CJK.fullmatch(text[i - 1]) and _CJK.fullmatch(text[i])
            and text[i - 1].isalpha() and text[i].isalpha()]


def whole_span(text: str, start: int, end: int) -> bool:
    def bound(ch: str) -> bool:
        return (ch.isalnum() or ch in "_\u200c\u200d" or unicodedata.category(ch).startswith("M")) and not (
            _CJK.fullmatch(ch) and ch.isalpha()
        )

    # A style switch in the middle of a word does not create a boundary.
    left = _INLINE.sub("", text[:start]) if start and text[start - 1] in ">}" else text[:start]
    right = _INLINE.sub("", text[end:]) if text[end:end + 1] in ("<", "{") else text[end:]
    return not ((left and bound(left[-1]) and bound(text[start]))
                or (right and bound(right[0]) and bound(text[end - 1])))


def internal_boundaries(text: str, width: int) -> set[int]:
    """Boundary offsets strictly inside a matched pair that fits on one line."""
    stack: list[int] = []
    inside: set[int] = set()
    for i, ch in enumerate(text):
        if ch == "(":
            stack.append(i)
        elif ch == ")" and stack:
            start = stack.pop()
            if i + 1 - start <= width:
                inside.update(range(start + 1, i + 1))
    return inside


def balanced_phrase_end(text, pos, left_len, right_len, width):
    """A natural pause is preferred only if both lines fit and neither is a stub."""
    return (0 < pos < len(text) and text[pos - 1] in ")،.؟!?,؛:;。！？、"
            and max(left_len, right_len) <= width
            and 4 * min(left_len, right_len) >= len(text))


def preferred_wrap(text, gaps, baseline, width, *, optional_breaks=False):
    # The reviewed phrase rule is for two lines. Keep the established
    # multi-break layout for cues which ask for three or more lines.
    if len(baseline) == 1:
        inside = internal_boundaries(text, width)
        choices = (p for p in gaps if p not in inside and text[p] == " "
                   and balanced_phrase_end(text, p, p, len(text) - p - 1, width))
        pause = min(choices, key=lambda p: abs(2 * p - len(text)), default=None)
        if pause is not None:
            return [pause]
    return prefer_intact_groups(text, gaps, baseline, width, optional_breaks=optional_breaks)


def prefer_intact_groups(text, gaps, baseline, width, *, optional_breaks=False):
    """Use caller-approved gaps; keep the line count unless a soft break is redundant."""
    if not baseline or "(" not in text:
        return baseline
    inside = internal_boundaries(text, width)
    if not inside.intersection(baseline):
        return baseline

    def after(i):
        return i + int(i < len(text) and text[i] == " ")

    # Don't introduce a longer over-limit line just to keep a group together.
    ends = [*baseline, len(text)]
    cap = max(width, *(b - a for a, b in zip([0, *map(after, baseline)], ends)))
    # For each reachable endpoint, keep the path with fewest splits inside
    # groups, then least movement from the original chosen line boundaries.
    states = {0: (0, 0, ())}
    shorter = () if optional_breaks and len(text) <= width else None
    for desired in baseline:
        next_states = {}
        for start, (cuts, movement, path) in states.items():
            j = bisect_left(gaps, start + 1)
            while j < len(gaps) and gaps[j] <= start + cap:
                pos = gaps[j]
                j += 1
                score = (cuts + int(pos in inside), movement + abs(pos - desired), (*path, pos))
                endpoint = after(pos)
                if endpoint not in next_states or score < next_states[endpoint]:
                    next_states[endpoint] = score
        states = next_states
        if optional_breaks and len(states) and cap == width:
            intact = min((score for start, score in states.items()
                          if score[0] == 0 and 0 < len(text) - start <= width), default=None)
            if intact is not None:
                shorter = intact[2]
    best = min((score for start, score in states.items() if 0 < len(text) - start <= cap), default=None)
    if shorter is not None and (best is None or best[0] > 0):
        return list(shorter)
    return list(best[2]) if best else baseline
