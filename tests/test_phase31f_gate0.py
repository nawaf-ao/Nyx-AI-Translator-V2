"""Phase 31f G0. Synthetic imports and in-process transports only."""
import json
from dataclasses import replace

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.benchmark import arms, cases, cli, dataset, scoring
from nyx_ai_translator.projects import cast_budget
from phase31b_gate5_support import root as root
from test_phase23_gate5_benchmark import SOURCES, evidence as evidence, write


def items(n=1):
    return [dataset.BenchmarkItem(str(i), "s", "e", str(i), f"Cue {i}", "نص", "control", "good",
                                  "none", "none", split="dev", speaker="Speaker",
                                  neighbors_before=["before"], neighbors_after=["after"]) for i in range(n)]


@pytest.fixture
def bench(tmp_path, monkeypatch):
    data = tmp_path / "bench"
    data.mkdir()
    dataset._write_items(data / "items.jsonl", items(21))
    gets, posts = [], []
    route = {"tag": "example", "context_length": 32000, "pricing": {"prompt": "0.000001", "completion": "0.000002"},
             "supported_parameters": ["temperature", "max_tokens", "response_format"]}
    cfg = core.default_config()
    cfg["providers"]["openrouter"].update(api_key="synthetic-marker", enabled=True)
    monkeypatch.setattr(core, "load_config", lambda: cfg)
    usage = {"cost": 0, "prompt_tokens": 12, "completion_tokens": 4}

    def pricing(url, **kw):
        gets.append(url)
        return {"data": {"endpoints": [route]}}

    def post(url, body, **kw):
        posts.append((body, kw["max_retries"]))
        raw = body["messages"][1]["content"]
        labels = raw.startswith("[")
        rows = [[i, "none", "unknown", "no", "ok"] if labels else [i, "G", "G", "ok"]
                for i, *_ in json.loads(raw if labels else raw.split("A, B. ")[1])]
        return {"usage": usage, "choices": [{"message": {"content": json.dumps({"rows": rows})}}]}

    monkeypatch.setattr(cast_budget, "json_get", pricing)
    monkeypatch.setattr(core, "json_http", post)
    return data, gets, posts, route, usage


def command(data, *args):
    return cli.main([*args, "--data", str(data)])


def test_default_judge_and_cache_only(bench, capsys):
    data, gets, posts, route, usage = bench
    args = ("score", "--arm", "stored")
    assert command(data, *args, "--max-usd", "2") == 0
    report = json.loads(capsys.readouterr().out)
    assert len(gets) == 1 and len(posts) == 3
    assert report["spend"]["usd"] == report["spend"]["reserved_usd"] == 0
    assert report["spend"]["requests"] == 3 and report["scored"] == 21
    for body, retries in posts:
        assert retries == 0 and body["temperature"] == 0 and "reasoning" not in body
        assert body["provider"] == {"only": ["example"], "allow_fallbacks": False, "require_parameters": True,
                                    "max_price": {"prompt": 1, "completion": 2, "request": 0}}
    assert command(data, *args) == command(data, *args, "--max-usd", "2") == 0
    assert len(gets) == 1 and len(posts) == 3


def test_models_share_cap_and_keep_reasoning(bench, capsys):
    data, gets, posts, route, usage = bench
    route["supported_parameters"].append("reasoning")
    usage["cost"] = 0.001
    assert command(data, "label-cases", "--cross-check", scoring.DEFAULT_JUDGE, "--max-usd", "0.02") == 0
    report = json.loads(capsys.readouterr().out)
    assert len(set(gets)) == len(gets) == 2 and len(posts) == 4
    assert report["spend"]["usd"] == 0.004 and report["cross_check"]["items"] == 21
    assert all(body["reasoning"] == {"effort": "low"} and retries == 0 for body, retries in posts)


def test_default_labeller_without_temperature(bench, capsys):
    data, gets, posts, route, usage = bench
    route["supported_parameters"] = ["max_tokens", "response_format", "reasoning"]
    usage["cost"] = 0.001
    assert command(data, "label-cases", "--max-usd", "0.05") == 0
    result = json.loads(capsys.readouterr().out)
    assert result["labelled"] == 21 and result["spend"]["usd"] == 0.002
    assert len(gets) == 1 and len(posts) == result["spend"]["requests"] == 2
    for body, retries in posts:
        assert body["model"] == cli.DEFAULT_LABELLER and "temperature" not in body
        assert body["reasoning"] == {"effort": "low"} and retries == 0
        assert body["provider"]["require_parameters"] and not body["provider"]["allow_fallbacks"]
        assert body["max_tokens"] > 0 and body["response_format"] == {"type": "json_object"}


@pytest.mark.parametrize(("problem", "hint"), [
    ("key", "API key"), ("custom", "custom endpoint"), ("missing", "--data"),
    ("syntax", "--candidates"), ("shape", "item_id"), ("unsafe", "ValueError"),
])
def test_safe_input_errors(bench, capsys, monkeypatch, problem, hint):
    data, gets, posts, *_ = bench
    args = ["score", "--arm", "stored", "--max-usd", "1"]
    provider = core.load_config()["providers"]["openrouter"]
    if problem == "key":
        provider["api_key"] = ""
    elif problem == "custom":
        provider["base_url"] = "https://custom.invalid/synthetic-marker"
    elif problem == "missing":
        data = data / "synthetic-marker"
    elif problem == "unsafe":
        def fail():
            raise ValueError("synthetic-marker")
        monkeypatch.setattr(core, "load_config", fail)
    else:
        path = data / "synthetic-marker.json"
        write(path, '{"synthetic-marker":' if problem == "syntax" else ["synthetic-marker"])
        args.extend(["--candidates", str(path)])
    assert command(data, *args) == 1
    out = capsys.readouterr()
    assert not gets and not posts
    assert "synthetic-marker" not in out.out + out.err and str(data) not in out.out
    assert hint in json.loads(out.out)["error"]


def test_inconsistent_grades_only_repeat_on_paid_runs(bench, root, capsys, monkeypatch):
    _, gets, posts, *_ = bench
    dataset._write_items(root / "items.jsonl", items(2))

    def disagree(url, body, **kw):
        cues = json.loads(body["messages"][1]["content"].split("A, B. ")[1])
        posts.append((len(cues), kw["max_retries"]))
        rows = [[i, "G", "S" if i == 0 else "G", ""] for i, *_ in cues]
        return {"usage": {"cost": 0.001}, "choices": [{"message": {"content": json.dumps(rows)}}]}

    monkeypatch.setattr(core, "json_http", disagree)
    for budget, requests in [("1", 1), ("0", 0), ("1", 1)]:
        assert command(root, "score", "--arm", "stored", "--max-usd", budget) == 0
        report = json.loads(capsys.readouterr().out)
        assert report["scored"] == report["unscored"] == 1
        assert report["spend"]["requests"] == requests and report["spend"]["usd"] == requests * 0.001
    assert len(gets) == 2 and posts == [(2, 0), (1, 0)]
    with pytest.raises(SystemExit) as done:
        cli.main(["score", "--help"])
    assert done.value.code == 0 and "charged again" in " ".join(capsys.readouterr().out.split())


def test_larger_budget_still_caps_each_request(bench, capsys):
    data, gets, posts, route, usage = bench
    route["pricing"].update(prompt="0", completion="0.001")
    usage["cost"] = 1
    assert command(data, "score", "--arm", "multi", "--max-usd", "2") == 1
    spent = json.loads(capsys.readouterr().out)["spend"]
    assert spent["usd"] == 2 and spent["reserved_usd"] == 0
    assert len(gets) == 1 and [body["max_tokens"] for body, _ in posts] == [1000, 1000]


@pytest.mark.parametrize("bad", ["nan", "inf", "-1"])
def test_invalid_cap(bench, bad):
    data, gets, posts, *_ = bench
    with pytest.raises(SystemExit):
        command(data, "calibrate", "--max-usd", bad)
    assert not gets and not posts


@pytest.mark.parametrize("failure", ["price", "response_format", "max_tokens", "custom",
                                     "too-expensive", "overrun", "timeout", "context"])
def test_refuse_or_stop(bench, monkeypatch, capsys, failure):
    data, gets, posts, route, usage = bench
    if failure == "price":
        route["pricing"]["prompt"] = "nan"
    elif failure in ("response_format", "max_tokens"):
        route["supported_parameters"].remove(failure)
    elif failure == "custom":
        core.load_config()["providers"]["openrouter"]["base_url"] = "https://custom.invalid"
    elif failure == "too-expensive":
        route["pricing"]["prompt"] = "1"
    elif failure == "context":
        route["context_length"] = True
    elif failure == "overrun":
        usage["cost"] = 0.1
    else:
        def timeout(*args, **kw):
            posts.append(kw["max_retries"])
            raise TimeoutError("synthetic-marker")
        monkeypatch.setattr(core, "json_http", timeout)
    assert command(data, "score", "--arm", "stored", "--max-usd", "0.05") == 1
    out = capsys.readouterr()
    assert "synthetic-marker" not in out.out + out.err
    assert len(posts) == int(failure in ("overrun", "timeout"))
    if failure == "timeout":
        assert posts == [0] and json.loads(out.out)["spend"]["reserved_usd"] > 0


@pytest.mark.parametrize("cost", [None, -1, True, float("nan"), "unknown"])
def test_unknown_usage_is_reserved_across_cross_check(bench, cost, capsys):
    data, gets, posts, route, usage = bench
    dataset._write_items(data / "items.jsonl", items())
    usage["cost"] = cost
    assert command(data, "label-cases", "--cross-check", scoring.DEFAULT_JUDGE, "--max-usd", "0.01") == 1
    spend = json.loads(capsys.readouterr().out)["spend"]
    assert len(posts) == spend["requests"] == 1 and posts[0][0]["max_tokens"] < 6000
    assert spend["usd"] == 0 and 0.009 < spend["reserved_usd"] <= 0.01


def test_calibrate_separates_cost_from_unknown(bench, capsys):
    data, gets, posts, route, usage = bench
    usage.clear()
    assert command(data, "calibrate", "--max-usd", "2") == 0
    result = json.loads(capsys.readouterr().out)
    assert len(posts) == 3 and len(gets) == 1 and result["controls"] == 21
    assert result["spend"]["usd"] == 0 and 0 < result["spend"]["reserved_usd"] < 0.1


@pytest.mark.parametrize("field", ["items_sha256", "split_sha256", "items", "seed", "newline", "broken"])
def test_verify_requires_recorded_evidence(tmp_path, evidence, field, capsys):
    data = tmp_path / "bench"
    manifest = dataset.import_benchmark(evidence, data, SOURCES)
    if field == "newline":
        path = data / "items.jsonl"
        path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    else:
        manifest[field] = "bad"
        write(data / "manifest.json", "{" if field == "broken" else manifest)
    assert command(data, "verify") == 1
    assert json.loads(capsys.readouterr().out)["ok"] is False


def test_untraceable_reimport(tmp_path, monkeypatch):
    monkeypatch.setattr(dataset, "build_items", lambda *args: (items(), {}))
    dataset.import_benchmark(tmp_path, tmp_path, {"dexter": "."})
    assert not dataset.verify_benchmark(tmp_path)["ok"]


def test_same_limited_cohort(bench, capsys):
    data, gets, posts, *_ = bench
    results = []
    for arm in ["one", "two"]:
        assert command(data, "score", "--arm", arm, "--limit", "7", "--max-usd", "1") == 0
        results.append(json.loads(capsys.readouterr().out))
    assert len(posts) == 1 and results[0]["cohort_sha256"] == results[1]["cohort_sha256"]


def test_zero_limit_sends_nothing(bench, capsys):
    data, gets, posts, *_ = bench
    assert command(data, "score", "--arm", "none", "--limit", "0", "--max-usd", "1") == 0
    assert not gets and not posts
    assert json.loads(capsys.readouterr().out)["items"] == 0


def test_ambiguous_receipts_do_not_seed_cache(tmp_path, evidence):
    dataset.import_benchmark(evidence, tmp_path, {"dexter": SOURCES["dexter"]})
    write(evidence / SOURCES["dexter"] / "judge-r1/one.json", {"rows": [
        ["c1", "S", "G", ""], ["S02E01:2", "S", "G", ""], ["S02E01:2", "G", "S", ""]]})
    assert scoring.seed_cache_from_phase21(tmp_path, evidence)["added"] == 0


def test_corrupt_reply_reason_does_not_poison_sibling(bench, capsys, monkeypatch):
    data, _, _, *_ = bench
    rows = [[0, "G", "G", "\ud800"], [1, "G", "G", "synthetic-marker"]]
    monkeypatch.setattr(core, "json_http", lambda *a, **kw: {
        "choices": [{"message": {"content": json.dumps({"rows": rows})}}], "usage": {"cost": 0}})
    assert command(data, "score", "--arm", "test", "--limit", "2", "--max-usd", "1") == 0
    assert json.loads(capsys.readouterr().out)["scored"] == 1
    assert "synthetic-marker" not in (data / "judgements.jsonl").read_text(encoding="utf-8")


def test_context_record_preferred_over_legacy(bench, capsys):
    data, _, posts, *_ = bench
    dataset._write_items(data / "items.jsonl", items())
    assert command(data, "score", "--arm", "one", "--max-usd", "1") == 0
    capsys.readouterr()
    path = data / "judgements.jsonl"
    row = json.loads(path.read_text(encoding="utf-8"))
    del row["context_sha256"], row["items_sha256"]
    row["key"] = scoring.judgement_key(scoring.DEFAULT_JUDGE, items()[0], "نص", "نص")
    row["grades"] = {scoring._sha("نص"): "C"}
    scoring.JudgementCache(path).add(row)
    assert command(data, "score", "--arm", "two", "--max-usd", "1") == 0
    result = json.loads(capsys.readouterr().out)
    assert result["legacy_context_unverified"] == 0 and result["controls"]["grade_G"] == 1
    assert len(posts) == 1


def test_sparse_candidates(bench, capsys):
    data, _, posts, *_ = bench
    sparse = data / "sparse.json"
    write(sparse, {"0": "نص", "1": "آخر", "2": " "})
    for cmd in ("score", "cases"):
        extra = ["--max-usd", "1"] if cmd == "score" else []
        assert command(data, cmd, "--arm", "a", "--candidates", str(sparse), *extra) == 0
        result = json.loads(capsys.readouterr().out)
        assert result["scored"] == 2 and result["unscored"] == 19
        assert result["coverage"] == {"translated": 1, "unchanged": 1, "failed": 1, "missing": 18}
    assert result["cases"]["unlabelled"]["controls"] == 2
    write(sparse, {})
    assert command(data, "score", "--arm", "empty", "--candidates", str(sparse), "--max-usd", "1") == 0
    assert json.loads(capsys.readouterr().out)["scored"] == 0 and len(posts) == 1


def test_failed_document_candidates_are_explicit(tmp_path, monkeypatch):
    doc = arms.episode_documents(items())[0]
    def fail(*args, **kwargs):
        raise ValueError("synthetic failure")

    monkeypatch.setattr(core, "translate_subtitle_file", fail)
    assert arms.translate_docs([doc], {}, tmp_path)[0] == {"0": ""}
    assert arms.full_review_docs([doc], {}, tmp_path / "missing", tmp_path, model="m")[0] == {"0": ""}


@pytest.mark.parametrize("field", ["speaker", "neighbors_before", "neighbors_after"])
def test_context_changes_invalidate_judgements(bench, field, capsys):
    data, _, posts, *_ = bench
    first = items()[0]
    sha = dataset._write_items(data / "items.jsonl", [first])
    assert command(data, "score", "--arm", "first", "--max-usd", "1") == 0
    capsys.readouterr()
    dataset._write_items(data / "items.jsonl", [replace(first, **{field: "Other" if field == "speaker" else ["Other"]})])
    assert command(data, "score", "--arm", "other") == 0
    assert json.loads(capsys.readouterr().out)["scored"] == 0
    row = json.loads((data / "judgements.jsonl").read_text(encoding="utf-8"))
    assert row["items_sha256"] == sha and row["context_sha256"] and len(posts) == 1


def test_legacy_and_phase21_replay(bench, evidence, capsys):
    data, gets, posts, *_ = bench
    dataset.import_benchmark(evidence, data, {"dexter": SOURCES["dexter"]})
    write(evidence / SOURCES["dexter"] / "judge-r1/one.json", {"rows": [["c1", "G", "G", "ok"]]})
    assert scoring.seed_cache_from_phase21(data, evidence)["added"] == 1
    cache = scoring.JudgementCache(data / "judgements.jsonl")
    item = next(i for i in dataset.load_items(data) if i.cue == "2")
    key = scoring.judgement_key(scoring.DEFAULT_JUDGE, item, item.nyx_output, item.nyx_output)
    cache.add({"key": key, "grades": {scoring._sha(item.nyx_output): "G"}, "item_id": item.item_id,
               "judge": scoring.DEFAULT_JUDGE, "rubric": scoring.RUBRIC_VERSION})
    for cmd in ("score", "cases"):
        assert command(data, cmd, "--arm", "stored", "--split", "all") == 0
        result = json.loads(capsys.readouterr().out)
        assert result["scored"] == result["legacy_context_unverified"] == 2
    assert not gets and not posts


@pytest.mark.parametrize("kind", ["judge", "labels"])
def test_jsonl_recovery(root, kind):
    path = root / "cache.jsonl"
    factory = scoring.JudgementCache if kind == "judge" else cases.LabelCache

    def fill(n):
        cache = factory(path)
        spend = scoring.Spend(1)
        if kind == "judge":
            scoring.score_arm(items(n), {str(i): "نص" for i in range(n)}, arm="a", cache=cache,
                              judge=lambda _: ([[0, "G", "G", "تم"]], {"cost": 0}), spend=spend)
        else:
            cases.label_items(items(n), model="m", cache=cache, spend=spend,
                              labeller=lambda _: ([[0, "none", "unknown", "no", "تم"]], {"cost": 0}))
        return cache

    fill(1)
    damaged = b"broken\n" + path.read_bytes() + b'{"key":"\xd8'
    path.write_bytes(damaged)
    cache = fill(2)
    assert cache.corrupt_lines == cache.torn_tail == 1 and len(cache.rows) == 2
    assert path.read_bytes().startswith(damaged + b"\n")
    path.write_bytes(path.read_bytes().rstrip(b"\n"))
    fill(3)
    loaded = factory(path)
    assert len(loaded.rows) == 3 and loaded.corrupt_lines == 2 and loaded.torn_tail == 0


def test_reject_ambiguous_judge_rows(tmp_path):
    rows = [[0, "G", "G", ""], [0, "C", "C", ""], [True, "G", "G", ""], [2, "S", "P", ""],
            [3, "G", "G", ""], [4, "X", "G", ""], [6, "G", "G", ""], [6, "G", "G", ""]]
    cache = scoring.JudgementCache(tmp_path / "cache")
    results = scoring.score_arm(items(7), {str(i): "نص" for i in range(7)}, arm="a", cache=cache,
                                judge=lambda _: (rows, {"cost": 0}), spend=scoring.Spend(1))
    assert list(results) == ["3"] and len(cache.rows) == 1


def test_reject_ambiguous_labels(tmp_path):
    rows = [[0, "m", "f", "no", ""], [0, "f", "m", "yes", ""], [1, "m", "m", "maybe", ""],
            [2, "m", "unknown", "no", ""]]
    cache = cases.LabelCache(tmp_path / "cache")
    labels = cases.label_items(items(4), model="m", cache=cache, labeller=lambda _: (rows, {}), spend=scoring.Spend(1))
    assert list(labels) == ["2"] and len(cache.rows) == 1
