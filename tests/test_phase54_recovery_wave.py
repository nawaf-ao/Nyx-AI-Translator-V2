"""A failed parallel wave must report lost replies in either chunk order."""

from http.client import RemoteDisconnected

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.pipeline import control
from test_phase33_gate2 import route as offline_route
from test_phase54_storage import _items, _source

route = offline_route


@pytest.mark.parametrize("lost", ["1", "3"])
@pytest.mark.parametrize("cancel", [False, True])
def test_lost_parallel_reply_precedes_quota_but_respects_stop(route, tmp_path, lost, cancel):
    cfg, install, calls = route
    source, slot = _source(tmp_path, (1, 2, 20, 21, 40, 41))
    cfg["general"].update(default_quality="fast", context_memory="none", batch_mode="fixed",
                          parallel=2, fallback_providers=[])
    cfg["_runtime"] = {"explicit_quality_controls": ["context_memory"]}
    usage = core.ProviderUsage()

    def answer(request, attempt):
        if lost in [row["id"] for row in _items(request)]:
            raise RemoteDisconnected()
        if cancel:
            raise control.JobStopped()
        raise core.ProviderError("quota", "Provider quota exhausted")

    install(answer)
    with pytest.raises(control.JobStopped if cancel else core.ProviderError) as caught:
        core.translate_subtitle_file(source, "en", "fr", "openrouter", cfg, resume=True, usage=usage)
    assert sorted([row["id"] for row in _items(req)] for req in calls) == [["1", "2"], ["3", "4"]]
    assert not slot.exists() and not list(tmp_path.glob("*.fr*.srt"))
    if not cancel:
        assert usage.request_count == 2
        assert caught.value.category == "delivery-uncertain" and not caught.value.retryable
        assert "billed" in str(caught.value)
