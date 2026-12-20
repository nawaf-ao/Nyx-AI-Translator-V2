"""Uncertain name checks stay in local QA even with a later matching speaker."""

import csv
import json

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.pipeline.context import ContextState


@pytest.mark.parametrize("mode,approved", [("balanced", False), ("refined", False), ("balanced", True)])
def test_only_approved_name_can_trigger_review(tmp_path, monkeypatch, mode, approved):
    source = tmp_path / "medal.en.ass"
    actor = "Cedar" if approved else "Silver"
    line = "Cedar arrived." if approved else "The Silver Medal!"
    source.write_text(
        "[Events]\nFormat: Start, End, Actor, Effect, Text\n"
        f"Dialogue: 0:00:01.00,0:00:05.00,Ann,,{line}\n"
        f"Dialogue: 0:00:06.00,0:00:09.00,{actor},,It was dark.\n",
        encoding="utf8",
    )
    calls = []
    replies = {line: "وصل الضيف." if approved else "الميدالية الفضية!", "It was dark.": "كان معتمًا."}

    def respond(url, payload, **kwargs):
        cues = json.loads(payload["messages"][-1]["content"].rsplit("Translate all subtitle text:\n", 1)[1])
        calls.append(cues)
        answer = {c["id"]: "وصل سيدار." if "address_check" in c else replies[c["text"]] for c in cues}
        return {"choices": [{"message": {"content": json.dumps(answer)}}]}

    monkeypatch.setattr(core, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(core, "json_http", respond)
    cfg = core.default_config()
    cfg["general"].update(default_quality=mode, fallback_providers=[], add_translator_note=False)
    cfg["providers"]["openrouter"]["api_key"] = "test-key"
    trace = {}
    report = tmp_path / "review.csv"
    context = ContextState(glossary={"Cedar": "سيدار"})
    out = core.translate_subtitle_file(source, "en", "ar", "openrouter", cfg, context_state=context,
                                       review_csv=report, trace=trace)
    if approved:
        assert len(calls) == 2 and [c["id"] for c in calls[1]] == ["1"]
        assert "وصل سيدار." in out.read_text(encoding="utf-8-sig")
        return
    assert len(calls) == 1 and len(calls[0]) == 2
    assert all(text in out.read_text(encoding="utf-8-sig") for text in replies.values())
    note, = [i for i in trace["professional_qa"]["issues"] if i["code"] == "possible-name"]
    assert note["cue_id"] == "1" and note["severity"] == "info"
    with report.open(encoding="utf-8-sig", newline="") as stream:
        first, second = csv.DictReader(stream)
    assert "possible-name" in first["warnings"] and first["severity"] == "ok"
    assert "possible-name" not in second["warnings"]
