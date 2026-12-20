import json

import pytest

from test_phase26_series_api import client, episode
from nyx_ai_translator import core
from nyx_ai_translator.projects import cast_budget
from nyx_ai_translator.benchmark.scoring import openrouter_judge


def test_name_instruction_ui_routes_follow_engine_aliases():
    from nyx_ai_translator.gui.providers import public_routes
    from nyx_ai_translator.pipeline.profiles import profile_generation_enforced
    from nyx_ai_translator.providers.routing import PROVIDER_ALIASES
    routes = [r for r in public_routes(core.default_config()) if r["value"] != "auto"]
    for alias, canonical in PROVIDER_ALIASES.items():
        route = next(r for r in routes if r["canonical"] == canonical)
        assert alias in route["aliases"]
        assert route["supports_name_instruction"] == profile_generation_enforced(alias)


@pytest.mark.parametrize("backup", ["free", "free:google", "ai:deepl", "local:argos", "unknown"])
def test_incompatible_backup_rejected_before_job_creation(tmp_path, backup):
    c = client(tmp_path)
    res = c.post("/api/jobs", json={"input_path":str(episode(tmp_path, "a.srt")),
        "input_mode":"subtitle", "provider":"openrouter", "character_name_style":"model-quotes",
        "fallback_providers":["ai:gemini", backup]})
    assert res.status_code == 400 and "backup translators: " + backup in res.text
    assert not c.get("/api/jobs").json()["jobs"]


def test_tracks_are_not_episodes_and_edits_survive_draft_export(tmp_path):
    c = client(tmp_path)
    def scan(files):
        return c.post("/api/season-terms", json={"inputs": list(map(str,files)), "min_episodes": 2}).json()
    files = [episode(tmp_path, "Show.S01E01.en.srt"), episode(tmp_path, "Show.S01E01.eng.sdh.srt")]
    result = scan(files)
    assert result["episodes"] == 1 and result["terms"] == [] and result["count_unit"] == "episodes"
    result = scan(files + [episode(tmp_path, "Show.S01E02.en.srt")])
    row = next(r for r in result["terms"] if r["source_term"] == "Ravenhold")
    assert row["episodes"] == 2 and row["occurrences"] == 4
    row.update(target_term="رافنهولد", status="approved")
    out = tmp_path / "draft.json"
    def export():
        return c.post("/api/season-terms/export", json={"entries":[row], "out":str(out)})
    assert export().status_code == 200
    assert json.loads(out.read_text(encoding="utf8"))["entries"] == [{**row,"status":"proposed"}]
    assert export().status_code == 400
    result = scan([episode(tmp_path,"Movie.One.en.srt"), episode(tmp_path,"Movie.Two.en.srt")])
    assert result["count_unit"] == "subtitle-groups" and result["episodes"] == 2


def test_series_import_only_approved_matching_pair(tmp_path):
    c = client(tmp_path)
    p = tmp_path / "terms.json"
    base = {"source_term":"Maya","source_language":"en","status":"approved"}
    p.write_text(json.dumps({"entries":[{**base,"target_term":"مايا","target_language":"ar"},
        {**base,"target_term":"Maja","target_language":"de"}]}), encoding="utf8")
    pair = {"show":"Pilot","source":"English","target":"ar"}
    assert c.post("/api/series/glossary",json={**pair,"import_path":str(p)}).json()["terms"] == 1
    assert c.get("/api/series/show",params=pair).json()["glossary"] == {"Maya":"مايا"}


def test_cast_cap_applies_before_any_paid_call(monkeypatch):
    cfg = core.default_config()
    cfg["providers"]["openrouter"]["api_key"] = "fixture"
    messages = [{"role":"user","content":"tiny fixture"}]
    route = {"tag":"example", "context_length":16000, "pricing":{"prompt":"0.000001","completion":"0.000002"}}
    monkeypatch.setattr(cast_budget, "json_get", lambda *a,**k: {"data":{"endpoints":[route]}})
    sent = []
    def capture(url, payload, **kw):
        sent.append((payload,kw))
        return {"choices":[{"message":{"content":'{"rows":[]}'}}]}
    monkeypatch.setattr(core,"json_http",capture)
    with pytest.raises(ValueError,match="No verified route"):
        openrouter_judge(cfg,"openai/example",cast_budget=0.00001)(messages)
    assert not sent
    openrouter_judge(cfg,"openai/example",cast_budget=0.003)(messages)
    payload, kwargs = sent[0]
    assert "temperature" not in payload and "reasoning" not in payload
    assert 256 <= payload["max_tokens"] < 1000 and kwargs["max_retries"] == 0
    assert payload["provider"] == {"only":["example"],"allow_fallbacks":False,"require_parameters":True,
                                   "max_price":{"prompt":1,"completion":2,"request":0}}
