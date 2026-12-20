"""Native MT context is source dialogue, not instructions, speaker labels or a glossary."""
import re

from nyx_ai_translator.pipeline.qa import _timestamp_seconds


def bind_deepl_neighbors(doc, provider, mode):
    units = doc.units
    for u in units:
        u.tags.pop("__deepl_context__", None)
    if provider != "deepl" or mode != "nearby":
        return
    def line(u):
        text = re.sub(r"<ASS_BREAK_\d+>", " ", u.text)
        text = re.sub(r"<(?:TAG|INLINE_TAG)_\d+>|<NYX_LITERAL_[a-f0-9]+_\d+>|\{[^{}]*\}", "", text)
        return " ".join(text.split())[:400]
    for i,u in enumerate(units):
        neighbors = []
        for j in (i-1,i+1):
            if not 0 <= j < len(units):
                continue
            a,b = sorted((i,j))
            end = _timestamp_seconds(units[a].tags.get("__end__",""))
            start = _timestamp_seconds(units[b].tags.get("__start__",""))
            if end is not None and start is not None and 0 <= start-end <= 8:
                neighbors.append(line(units[j]))
        context = " ".join(filter(None,neighbors))
        if context:
            u.tags["__deepl_context__"] = context
