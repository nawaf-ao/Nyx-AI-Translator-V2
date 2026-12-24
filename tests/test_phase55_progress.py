"""Optional review progress describes candidates even when a checkpoint prevents any send."""

from http.client import RemoteDisconnected
from pathlib import Path
import shutil
import subprocess

import pytest

from nyx_ai_translator.models import ProviderUsage
from test_phase54_recovery import DRAFT, EDIT, SOURCE, _fixture, _force, _run, _subtitle, _transport


ONE = "Checking 1 cue for optional review"
TWO = "Checking 2 cues for optional review"


@pytest.mark.parametrize("ids", [(), ("2",), ("1", "2")])
def test_review_count_precedes_each_dispatched_check(tmp_path, monkeypatch, ids):
    source, cfg = _fixture(tmp_path)
    _force(monkeypatch, *ids)
    sent = _transport(monkeypatch, DRAFT, *({key: EDIT[key]} for key in ids))
    messages, usage = [], ProviderUsage()
    out = _run(source, cfg, progress=messages.append, usage=usage)
    checks = [f"Semantic review: checking cue {key}" for key in ids]
    expected = ([ONE if len(ids) == 1 else TWO] if ids else []) + checks
    assert [line for line in messages if line.endswith("for optional review")
            or line.startswith("Semantic review: checking cue")] == expected
    assert not any("revising" in line for line in messages)
    assert [host for host, _ in sent] == ["openrouter.ai"] * (1 + len(ids))
    assert sent[0][1] == [{"id": key, "text": text} for key, text in SOURCE.items()]
    assert [items for _, items in sent[1:]] == [
        [{"id": key, "text": SOURCE[key], "draft_translation": DRAFT[key]}] for key in ids]
    assert usage.request_count == len(sent) and usage.semantic_review_cue_count == len(ids)
    expected_lines = [EDIT[key] if key in ids else DRAFT[key] for key in SOURCE]
    assert out.read_text("utf-8-sig") == _subtitle(expected_lines)


@pytest.mark.parametrize("lost", [True, False])
def test_review_count_on_local_replay_is_not_a_dispatch(tmp_path, monkeypatch, lost):
    source, cfg = _fixture(tmp_path, review_max_cues=3)
    original = source.read_bytes()
    _force(monkeypatch, "1", "2")
    sent = _transport(monkeypatch, DRAFT, {"1": EDIT["1"]}, RemoteDisconnected() if lost else 402)
    first = _run(source, cfg, progress=None)
    assert [[row["id"] for row in items] for _, items in sent] == [["1", "2"], ["1"], ["2"]]
    before = first.read_bytes()
    saved = {"1": EDIT["1"], "2": DRAFT["2"]}
    assert first.read_text("utf-8-sig") == _subtitle(saved.values())
    cfg["general"]["bilingual_output"] = True
    messages, trace, usage = [], {}, ProviderUsage()
    replay = _run(source, cfg, progress=messages.append, trace=trace, usage=usage)
    assert len(sent) == 3
    assert usage.request_count == usage.semantic_review_cue_count == usage.retry_count == 0
    assert messages.count(TWO) == 1
    assert not any("revising" in message or "checking cue " in message for message in messages)
    warning = trace["review_incomplete"]
    assert warning["category"] == ("delivery-uncertain" if lost else "quota")
    assert warning["unknown_charge"] is lost
    assert messages.index(TWO) < messages.index("Warning: " + warning["message"])
    assert source.read_bytes() == original and first.read_bytes() == before
    assert replay.read_text("utf-8-sig") == _subtitle([SOURCE[k] + "\n" + saved[k] for k in SOURCE])


def test_review_candidates_in_localized_jobs_and_folder_progress():
    node = shutil.which("node")
    if not node:
        pytest.skip("requires Node.js")
    root = Path(__file__).parents[1] / "nyx_ai_translator/gui/static"
    source = (root / "nyx.js").read_text("utf-8")
    script = "const window = {};\n"
    script += source[source.index("function t("):source.index("// Previews live only")]
    script += source[source.index("function isolate(value)"):source.index("\n}", source.index("function isolate(value)")) + 2]
    script += "\n" + source[source.index("function jobMessage("):source.index("function jobDetails(")]
    script += r"""
const assert = require('node:assert/strict');
let uiLocale;
for (const lang of ['en','ar','fa','id','fr','vi','pt-BR','da','es','it']) {
  uiLocale = require('./locales/' + lang + '.json');
  for (const n of [1, 2, 17]) {
    const key = n === 1 ? 'Checking 1 cue for optional review' : 'Checking {count} cues for optional review';
    const translation = uiLocale.strings[key];
    assert.ok(translation?.trim());
    if (lang !== 'en') assert.notEqual(translation, key);
    const message = key.replace('{count}', n);
    const expected = translation.replace('{count}', n);
    if (n > 1) assert.ok(expected.includes(String(n)));
    assert.equal(jobMessage({message}), expected);
    assert.equal(jobMessage({message:'[item.srt] ' + message}), isolate('item.srt') + ' · ' + expected);
  }
}
"""
    subprocess.run([node, "-"], input=script, cwd=root, encoding="utf-8", check=True, timeout=10)
