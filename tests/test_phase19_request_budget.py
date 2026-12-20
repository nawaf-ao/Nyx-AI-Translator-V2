import pytest

from nyx_ai_translator import core
from nyx_ai_translator.models import PartialTranslationError, RequestBudgetError, TranslationUnit
from nyx_ai_translator.pipeline.request_budget import check_request_budget
from nyx_ai_translator.providers.fallback import route_with_fallback


@pytest.mark.parametrize("error", [RequestBudgetError("too big"), PartialTranslationError("missing", {"1": "good"})])
def test_local_budget_and_partial_results_do_not_trigger_provider_fallback(error):
    calls = []
    def primary():
        raise error
    with pytest.raises(type(error)):
        route_with_fallback("openrouter", ["free"], {"openrouter": primary, "free": lambda: calls.append(True) or {}})
    assert not calls


def test_guard_includes_context_and_output_reserve():
    units = [TranslationUnit("1", "hello", "hello")]
    check_request_budget([{"role": "user", "content": "hello"}], units, 1024)
    with pytest.raises(RequestBudgetError, match="output allowance"):
        check_request_budget([{"role": "system", "content": "中" * 1000}], units, 1024)
    check_request_budget([{"role": "system", "content": "中" * 1000}], units, 0)


def test_real_dispatch_splits_before_transport_and_preserves_single_cue(monkeypatch):
    units = [TranslationUnit(str(i), "hello " * 100, "") for i in range(8)]
    cfg = core.default_config()
    cfg["general"]["request_token_limit"] = 4096
    sent = []
    def backend(chunk, *_args, **_kwargs):
        sent.append(len(chunk))
        return {u.id: "Bonjour" for u in chunk}
    monkeypatch.setattr(core, "translate_openai_compatible", backend)
    result = core._translate_chunk_adaptive(units, "en", "fr", "openrouter", cfg)
    assert list(result) == [u.id for u in units]
    assert max(sent) < 8
    sent.clear()
    huge = [TranslationUnit("big", "中" * 10000, "")]
    with pytest.raises(RequestBudgetError):
        core._translate_chunk_adaptive(huge, "en", "fr", "openrouter", cfg)
    assert sent == []
