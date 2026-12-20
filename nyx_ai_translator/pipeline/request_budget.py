"""Local whole-request estimate guard; no tokenizer or network side effects."""
from __future__ import annotations

import json
import math

from nyx_ai_translator.models import RequestBudgetError, TranslationUnit
from nyx_ai_translator.pipeline.context import estimate_context_tokens


def check_request_budget(messages: list[dict[str, str]], units: list[TranslationUnit], limit: int) -> None:
    if limit == 0:
        return
    if limit < 1024:
        raise RequestBudgetError("request token limit must be 0 (off) or at least 1024")
    input_tokens = estimate_context_tokens(json.dumps(messages, ensure_ascii=False))
    output_reserve = max(256, 2 * estimate_context_tokens(json.dumps(
        [{"id": u.id, "text": u.text} for u in units], ensure_ascii=False)))
    margin = math.ceil(limit * 0.1)
    if input_tokens + output_reserve + margin > limit:
        raise RequestBudgetError(
            f"estimated request budget exceeded: input={input_tokens}, output allowance={output_reserve}, "
            f"safety margin={margin}, limit={limit}. Reduce context or increase the limit; "
            "an oversized single cue is never silently truncated."
        )
