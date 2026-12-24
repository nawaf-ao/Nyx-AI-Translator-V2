"""Optional semantic review is bounded, resumable and never required for a valid draft."""
from __future__ import annotations

import copy
import csv
import io
import json
import subprocess
import sys
from http.client import RemoteDisconnected
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.models import ProviderError, ProviderUsage
from nyx_ai_translator.pipeline import checkpoint, control, memory
from nyx_ai_translator.providers import http
from nyx_ai_translator.providers.protocol import PAYLOAD_HEADER
from nyx_ai_translator.storage import publication


SOURCE = {"1": "Take the stairs.", "2": "Close the windows."}
DRAFT = {"1": "Prends les escaliers.", "2": "Ferme les fenêtres."}
EDIT = {"1": "Prenez les escaliers.", "2": "Fermez les fenêtres."}
WARNING = "Subtitle saved — review incomplete"


def _subtitle(lines):
    return "\n\n".join(
        f"{i}\n00:00:0{2*i-1},000 --> 00:00:0{2*i+1},000\n{text}"
        for i, text in enumerate(lines, 1)
    ) + "\n"


def _fixture(folder, **settings):
    source = folder / "stairs.en.srt"
    source.write_text(_subtitle(SOURCE.values()), encoding="utf-8")
    cfg = core.default_config()
    cfg["general"].update(default_quality="refined", add_translator_note=False, **settings)
    for name in ("openrouter", "openai"):
        cfg["providers"][name].update(enabled=True, api_key="offline")
    return source, cfg


def _force(monkeypatch, *ids):
    def selected(doc, values, **kwargs):
        return [core.retry_unit(u, values[u.id]) for u in doc.units if u.id in ids]

    monkeypatch.setattr(core, "selective_review_candidates", selected)


def _transport(monkeypatch, *replies):
    """Each item is one HTTP attempt, including retries or a switch to another route."""
    sent = []

    def send(request, *, timeout):
        payload = json.loads(request.data)
        content = payload["messages"][-1]["content"]
        rows = json.loads(content.rpartition(PAYLOAD_HEADER)[2])
        assert "review_outcomes" not in content and "review_cue_passes" not in content
        sent.append((request.host, rows))
        if len(sent) > len(replies):
            pytest.fail(f"unexpected provider attempt {len(sent)}")
        reply = replies[len(sent) - 1]
        if isinstance(reply, int):
            raise HTTPError(request.full_url, reply, "offline", {}, io.BytesIO(b"{}"))
        if isinstance(reply, BaseException):
            raise reply
        assert [row["id"] for row in rows] == list(reply)
        result = {"choices": [{"message": {"content": json.dumps(reply)}}]}
        return io.BytesIO(json.dumps(result).encode())

    monkeypatch.setattr(http, "open_provider_request", send)
    monkeypatch.setattr(control, "retry_wait", lambda *a: None)
    return sent


def _run(source, cfg, *, resume=True, **kwargs):
    return core.translate_subtitle_file(source, "en", "fr", "openrouter", cfg, resume=resume, **kwargs)


def _saved(source):
    path, = (source.parent / ".nyx-progress").glob("*.json")
    return path, json.loads(path.read_text(encoding="utf-8"))


def _estimate(source, cfg):
    return core.estimate_file(source, cfg=cfg, provider="openrouter", source_language="en",
                              targets=("fr",), resume=True)


@pytest.mark.parametrize("accepted", [0, 1], ids=["after-primary", "between-reviews"])
def test_stop_before_review_reservation_preserves_unspent_budget(tmp_path, monkeypatch, accepted):
    source, cfg = _fixture(tmp_path, review_max_cues=2)
    _force(monkeypatch, "1", "2")
    sent = _transport(monkeypatch, DRAFT, {"1": EDIT["1"]}, {"2": EDIT["2"]})

    def stop():
        if len(sent) == 1 + accepted:
            raise control.JobStopped()

    with control.controlled(stop), pytest.raises(control.JobStopped):
        _run(source, cfg)
    assert len(sent) == 1 + accepted and list(tmp_path.glob("*.srt")) == [source]
    _, saved = _saved(source)
    assert saved["review_cue_passes"] == accepted
    assert saved["context_metadata"].get("review_outcomes", []) == [
        {"id": "1", "pass": "ordinary", "state": "accepted"}] * accepted
    assert saved["translations"] == {**DRAFT, "1": EDIT["1"] if accepted else DRAFT["1"]}

    trace, messages = {}, []
    out = _run(source, cfg, trace=trace, progress=messages.append)
    assert [[row["id"] for row in rows] for _, rows in sent] == [["1", "2"], ["1"], ["2"]]
    assert _saved(source)[1]["review_cue_passes"] == 2
    assert "review_incomplete" not in trace
    assert not any(WARNING in message or "may have been billed" in message for message in messages)
    assert out.read_text(encoding="utf-8-sig") == _subtitle(EDIT.values())


@pytest.mark.parametrize("explicit,limit,expected", [(False, 2, 0), (True, 1, 0), (True, 2, 1)])
def test_original_auth_error_then_resume_uses_saved_primary(tmp_path, monkeypatch, explicit, limit, expected):
    source, cfg = _fixture(tmp_path, review_max_cues=limit)
    _force(monkeypatch, "1")
    sent = _transport(monkeypatch, DRAFT, 401, {"1": EDIT["1"]})
    with pytest.raises(ProviderError, match="authentication"):
        _run(source, cfg)
    assert len(sent) == 2 and list(tmp_path.glob("*.srt")) == [source]
    _, saved = _saved(source)
    assert saved["translations"] == DRAFT and saved["review_cue_passes"] == 1
    assert saved["context_metadata"]["review_outcomes"] == [
        {"id": "1", "pass": "ordinary", "state": "rejected"}]
    cfg.setdefault("_runtime", {})["retry_rejected_review"] = explicit
    cfg["providers"]["openrouter"]["api_key"] = "offline-updated"
    estimate = _estimate(source, cfg)
    assert not estimate.get("resume_blocked") and estimate["estimated_requests"] == expected
    trace, messages = {}, []
    out = _run(source, cfg, trace=trace, progress=messages.append)
    assert len(sent) == 2 + expected
    assert out.read_text(encoding="utf-8-sig") == _subtitle([EDIT["1"] if expected else DRAFT["1"], DRAFT["2"]])
    if expected:
        assert "review_incomplete" not in trace
        assert sent[-1][1] == sent[1][1]
    else:
        status = trace["review_incomplete"]
        assert status["category"] == "rejected" and not status["unknown_charge"]
        assert status["cue_ids"] == ["1"] and "quota" not in status["message"]
        assert "The provider rejected the optional review. Check the provider settings." in status["message"]
        assert any(status["message"] in message for message in messages)
    assert _saved(source)[1]["review_cue_passes"] == 1 + expected


@pytest.mark.parametrize("failure", [401, 402])
def test_cli_resume_estimate_only_forecasts_explicit_review_retry(tmp_path, monkeypatch, capsys, failure):
    source, cfg = _fixture(tmp_path)
    _force(monkeypatch, "1")
    sent = _transport(monkeypatch, DRAFT, failure, {"1": EDIT["1"]})
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "cfg")
    monkeypatch.setattr(core, "load_config", lambda: copy.deepcopy(cfg))
    args = ["--subtitle", str(source), "--provider", "openrouter", "--from", "en", "--to", "fr",
            "--quality", "refined", "--review-max-cues", "2", "--resume"]
    assert core.main(args) == (1 if failure == 401 else 0)
    capsys.readouterr()
    assert len(sent) == 2
    slot, _ = _saved(source)
    previous = slot.read_bytes()
    assert core.main([*args, "--estimate-only"]) == 0
    estimate = json.loads(capsys.readouterr().out.rpartition("estimate: ")[2])
    assert len(sent) == 2 and slot.read_bytes() == previous
    assert not estimate.get("resume_blocked") and estimate["estimated_requests"] == 1
    assert estimate["components"]["translation_requests"] == 0
    assert estimate["components"]["possible_semantic_review_requests"] == 1
    assert core.main(args) == 0
    out = Path(capsys.readouterr().out.strip().splitlines()[-1])
    assert len(sent) == 3 and sent[1] == sent[2]
    opening = "0\n00:00:00,000 --> 00:00:03,000\n" + r"{\an8}Translated by SubNyx" + "\n\n"
    assert out.read_text(encoding="utf-8-sig") == opening + _subtitle([EDIT["1"], DRAFT["2"]])


@pytest.mark.parametrize("retry,limit,expected", [(True, 2, 1), (False, 2, 0), (True, 1, 0)])
def test_rejected_review_retry_estimate_matches_dispatch_without_fallback(tmp_path, monkeypatch, retry, limit, expected):
    source, cfg = _fixture(tmp_path, fallback_providers=["openai"], review_max_cues=limit)
    _force(monkeypatch, "1")
    sent = _transport(monkeypatch, DRAFT, 402, 402)
    out = _run(source, cfg, progress=lambda _: None)
    cfg.setdefault("_runtime", {})["retry_rejected_review"] = retry
    estimate = _estimate(source, cfg)
    assert len(sent) == 2 and not estimate.get("resume_blocked")
    assert estimate["components"]["translation_requests"] == 0
    assert estimate["components"]["possible_semantic_review_requests"] == expected
    assert estimate["estimated_requests"] == expected
    if expected:
        assert estimate["estimated_input_tokens"] > 0 and estimate["estimated_output_tokens"] > 0
    assert _run(source, cfg, progress=lambda _: None).read_bytes() == out.read_bytes()
    assert [host for host, _ in sent] == ["openrouter.ai"] * (2 + expected)


@pytest.mark.parametrize("glossary,full", [(True, False), (False, True), (True, True)])
def test_uncertain_resume_estimate_excludes_skipped_work(tmp_path, monkeypatch, glossary, full):
    source, cfg = _fixture(tmp_path, glossary_analysis="ai" if glossary else "off", full_review=full)
    _force(monkeypatch, "1")
    analysis = []
    monkeypatch.setattr(core, "analyze_glossary_with_provider", lambda *a, **kw: analysis.append(True) or [])
    monkeypatch.setattr(core, "run_full_review", lambda *a, **kw: pytest.fail("post-save dispatch"))
    sent = _transport(monkeypatch, DRAFT, RemoteDisconnected())
    out = _run(source, cfg, progress=lambda _: None)
    cfg.setdefault("_runtime", {})["retry_rejected_review"] = True
    estimate = _estimate(source, cfg)
    assert estimate["components"]["ai_glossary_requests"] == 0
    assert estimate["components"]["best_quality_full_review_requests"] == 0
    assert estimate["estimated_requests"] == 0 and not estimate.get("resume_blocked")
    assert _run(source, cfg, progress=lambda _: None).read_bytes() == out.read_bytes()
    assert len(sent) == 2 and len(analysis) == int(glossary)


@pytest.mark.parametrize("failure", [401, 402, RemoteDisconnected()])
def test_optional_review_does_not_fall_back_after_terminal_failure(tmp_path, monkeypatch, failure):
    source, cfg = _fixture(tmp_path, fallback_providers=["openai"])
    _force(monkeypatch, "1")
    sent = _transport(monkeypatch, DRAFT, failure, {"1": EDIT["1"]})
    messages = []
    if failure == 401:
        with pytest.raises(ProviderError) as error:
            _run(source, cfg, progress=messages.append)
        assert error.value.category == "authentication"
        assert list(tmp_path.glob("*.srt")) == [source]
    else:
        out = _run(source, cfg, progress=messages.append)
        assert out.read_text(encoding="utf-8-sig") == _subtitle(DRAFT.values())
        assert any(WARNING in message for message in messages)
    assert [host for host, _ in sent] == ["openrouter.ai"] * 2


@pytest.mark.parametrize("backups", [False, True])
def test_persistent_503_keeps_bounded_retries_and_draft_or_permitted_backup(tmp_path, monkeypatch, backups):
    source, cfg = _fixture(tmp_path, fallback_providers=["openai"] if backups else [])
    _force(monkeypatch, "2")
    sent = _transport(monkeypatch, DRAFT, 503, 503, 503, {"2": EDIT["2"]})
    trace, usage = {}, ProviderUsage()
    out = _run(source, cfg, trace=trace, usage=usage)
    assert [host for host, _ in sent] == ["openrouter.ai"] * 4 + (["api.openai.com"] if backups else [])
    assert usage.retry_count == 2
    assert trace["selective_review"]["skip_categories"] == ([] if backups else ["provider-unavailable"])
    assert trace["selective_review"]["review_policy"]["used_cue_passes"] == 1
    expected = [DRAFT["1"], EDIT["2"] if backups else DRAFT["2"]]
    assert out.read_text(encoding="utf-8-sig") == _subtitle(expected)
    resumed = {}
    assert _run(source, cfg, trace=resumed).read_bytes() == out.read_bytes()
    assert not resumed["selective_review"]["request_made"]
    assert resumed["selective_review"]["skipped_ids"] == ([] if backups else ["2"])
    assert resumed["selective_review"]["skip_categories"] == ([] if backups else ["previously-skipped"])


@pytest.mark.parametrize("resume", [False, True])
@pytest.mark.parametrize("lost", [False, True])
def test_optional_failure_stops_every_later_send_and_warns_only_after_save(tmp_path, monkeypatch, resume, lost):
    source, cfg = _fixture(tmp_path, full_review=True)
    _force(monkeypatch, "1", "2")
    sent = _transport(monkeypatch, DRAFT, RemoteDisconnected() if lost else 402)
    monkeypatch.setattr(core, "run_full_review", lambda *a, **kw: pytest.fail("post-save dispatch"))
    monkeypatch.setattr(core.preparation, "alignment_requests", lambda *a: (
        [core.TranslationUnit("style-1", "stairs", "stairs")], {"style-1": ("1", "<TAG_1>", "<TAG_2>")}))
    trace, usage, events = {}, ProviderUsage(), []
    with publication.collect() as evidence:
        evidence.on_saved = lambda kind, path, digest: events.append(kind)
        result = _run(source, cfg, resume=resume, trace=trace, usage=usage, progress=events.append, review_csv=True)
    assert sent == [
        ("openrouter.ai", [{"id": uid, "text": source_text} for uid, source_text in SOURCE.items()]),
        ("openrouter.ai", [{"id": "1", "text": SOURCE["1"], "draft_translation": DRAFT["1"]}]),
    ]
    assert usage.request_count == 2 and usage.semantic_review_cue_count == 1
    assert usage.semantic_strict_retry_cue_count == usage.style_alignment_span_count == 0
    assert result.read_text(encoding="utf-8-sig") == _subtitle(DRAFT.values())
    assert source.read_text(encoding="utf-8") == _subtitle(SOURCE.values())
    status = trace["review_incomplete"]
    assert status["category"] == ("delivery-uncertain" if lost else "quota")
    assert status["unknown_charge"] is lost
    assert status["cue_ids"] == ["1", "2"]
    assert status["message"].startswith(WARNING) and str(result) in status["message"]
    assert ("may have been billed" in status["message"]) is lost
    assert status["message"] in evidence.warnings == trace["publication_warnings"]
    assert events.index("translated-output") < events.index("Warning: " + status["message"])
    assert trace["best_review"]["state"] == "skipped"
    with result.with_suffix(".review.csv").open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert [row["translated"] for row in rows] == list(DRAFT.values())
    assert all(WARNING in row["warnings"] for row in rows)
    if resume:
        _, saved = _saved(source)
        assert saved["review_cue_passes"] == 1
        assert saved["context_metadata"]["review_outcomes"] == [
            {"id": "1", "pass": "ordinary", "state": "reserved" if lost else "quota"}]
    else:
        assert not (tmp_path / ".nyx-progress").exists()


@pytest.mark.parametrize("limit,lost,expected_retry", [(3, False, True), (2, False, False), (3, True, False)])
def test_only_explicit_retry_of_rejected_review_with_budget(tmp_path, monkeypatch, limit, lost, expected_retry):
    source, cfg = _fixture(tmp_path, review_max_cues=limit)
    _force(monkeypatch, "1", "2")
    sent = _transport(monkeypatch, DRAFT, {"1": EDIT["1"]}, RemoteDisconnected() if lost else 402,
                      {"2": EDIT["2"]})
    trace = {}
    out = _run(source, cfg, trace=trace, progress=lambda _: None)
    expected = {**DRAFT, "1": EDIT["1"]}
    assert out.read_text(encoding="utf-8-sig") == _subtitle(expected.values())
    assert trace["review_incomplete"]["cue_ids"] == ["2"]
    slot, saved = _saved(source)
    assert saved["translations"] == expected and saved["review_cue_passes"] == 2
    assert [r["state"] for r in saved["context_metadata"]["review_outcomes"]] == [
        "accepted", "reserved" if lost else "quota"]
    cfg["general"].update(default_artifact_directory=str(tmp_path / "reports"), default_review_html=True)
    automatic = _run(source, cfg, progress=lambda _: None)
    assert automatic != out and automatic.read_bytes() == out.read_bytes()
    assert len(sent) == 3
    cfg.setdefault("_runtime", {})["retry_rejected_review"] = True
    cfg["general"]["bilingual_output"] = True
    trace = {}
    manual = _run(source, cfg, trace=trace, progress=lambda _: None)
    assert ["".join(item["id"] for item in rows) for _, rows in sent] == ["12", "1", "2"] + (
        ["2"] if expected_retry else [])
    assert ("review_incomplete" not in trace) is expected_retry
    final = EDIT if expected_retry else expected
    assert manual.read_text(encoding="utf-8-sig") == _subtitle([SOURCE[i] + "\n" + final[i] for i in SOURCE])
    assert _run(source, cfg, progress=lambda _: None).read_bytes() == manual.read_bytes()
    assert len(sent) == 3 + int(expected_retry)
    current, saved = _saved(source)
    assert current == slot and saved["translations"] == final
    assert saved["review_cue_passes"] == 2 + int(expected_retry)


@pytest.mark.parametrize("lost", [False, True])
def test_strict_pass_resumes_without_repeating_ordinary_or_lost_pass(tmp_path, monkeypatch, lost):
    source, cfg = _fixture(tmp_path)
    _force(monkeypatch, "1")
    sent = _transport(monkeypatch, DRAFT, {"1": "Emprunte les escaliers."},
                      RemoteDisconnected() if lost else 402, {"1": EDIT["1"]})
    severity, translate = core.unit_review_severity, core.translate_units
    strict = []

    def require_strict(unit, reply, *args, **kwargs):
        if reply == "Emprunte les escaliers.":
            return "warning", "synthetic review warning"
        return severity(unit, reply, *args, **kwargs)

    def observe(units, *args, **kwargs):
        strict.append(bool(units[0].tags.get("__review_strict__")))
        return translate(units, *args, **kwargs)

    monkeypatch.setattr(core, "unit_review_severity", require_strict)
    monkeypatch.setattr(core, "translate_units", observe)
    first = _run(source, cfg, progress=lambda _: None)
    assert first.read_text(encoding="utf-8-sig") == _subtitle(DRAFT.values())
    _, saved = _saved(source)
    assert saved["context_metadata"]["review_outcomes"] == [
        {"id": "1", "pass": "ordinary", "state": "strict-needed"},
        {"id": "1", "pass": "strict", "state": "reserved" if lost else "quota"},
    ]
    cfg.setdefault("_runtime", {})["retry_rejected_review"] = True
    for _ in range(2):
        out = _run(source, cfg, progress=lambda _: None)
        assert out.read_text(encoding="utf-8-sig") == _subtitle([DRAFT["1"] if lost else EDIT["1"], DRAFT["2"]])
    assert strict == [False, False, True] + ([] if lost else [True])
    assert len(sent) == len(strict)
    assert all(rows[0]["draft_translation"] == DRAFT["1"] for _, rows in sent[1:])


@pytest.mark.parametrize("stage", ["dispatch", "response"])
@pytest.mark.slow
def test_abrupt_exit_after_review_dispatch_never_repeats_it(tmp_path, monkeypatch, stage):
    child = """
import os, sys
from pathlib import Path
import pytest
sys.path.insert(0, 'tests')
import test_phase54_recovery as checks
source, cfg = checks._fixture(Path(sys.argv[1]))
patch = pytest.MonkeyPatch()
checks._force(patch, "1", "2")
sent = checks._transport(patch, checks.DRAFT, {"1": checks.EDIT["1"]}, {"2": checks.EDIT["2"]})
send, save = checks.http.open_provider_request, checks.core.save_checkpoint
def transport(*args, **kwargs):
    response = send(*args, **kwargs)
    if len(sent) == 3 and sys.argv[2] == "dispatch":
        os._exit(73)
    return response
def commit(*args, **kwargs):
    if len(sent) == 3 and args[6] == checks.EDIT and sys.argv[2] == "response":
        os._exit(74)
    return save(*args, **kwargs)
patch.setattr(checks.http, "open_provider_request", transport)
patch.setattr(checks.core, "save_checkpoint", commit)
checks._run(source, cfg)
"""
    result = subprocess.run([sys.executable, "-c", child, str(tmp_path), stage],
                            cwd=Path(__file__).resolve().parents[1], timeout=45)
    assert result.returncode == (73 if stage == "dispatch" else 74)
    source, cfg = _fixture(tmp_path)
    _force(monkeypatch, "1", "2")
    sent = _transport(monkeypatch)
    _, saved = _saved(source)
    assert saved["review_cue_passes"] == 2
    assert saved["context_metadata"]["review_outcomes"][-1]["state"] == "reserved"
    trace = {}
    cfg.setdefault("_runtime", {})["retry_rejected_review"] = True
    out = _run(source, cfg, trace=trace, progress=lambda _: None)
    assert sent == [] and trace["review_incomplete"]["unknown_charge"]
    assert out.read_text(encoding="utf-8-sig") == _subtitle([EDIT["1"], DRAFT["2"]])


def test_natural_review_skips_shortening_and_glossary_restart(tmp_path, monkeypatch):
    source, cfg = _fixture(tmp_path, glossary_analysis="ai", style_profile="netflix-arabic",
                           shorten_long_dialogue=True)
    draft = {"1": "اصعد الدرج للوصول إلى الطابق العلوي حيث ينتظرك أصدقاؤك منذ ساعات طويلة قبل غروب الشمس.",
             "2": "أغلق النوافذ."}
    glossary = []
    monkeypatch.setattr(core, "analyze_glossary_with_provider", lambda *a, **kw: glossary.append(True) or [])
    monkeypatch.setattr(core, "shorten_long_dialogue", lambda *a, **kw: pytest.fail("shortening after lost reply"))
    sent = _transport(monkeypatch, draft, RemoteDisconnected())
    for _ in range(2):
        out = core.translate_subtitle_file(source, "en", "ar", "openrouter", cfg,
                                           resume=True, progress=lambda _: None)
        assert all(text in out.read_text(encoding="utf-8-sig") for text in draft.values())
    assert glossary == [True] and len(sent) == 2
    assert sent[1][1][0]["id"] == "1"
    assert sent[1][1][0]["draft_translation"] == draft["1"]


def test_optional_pre_dispatch_failure_keeps_existing_warning_and_next_review(tmp_path, monkeypatch):
    source, cfg = _fixture(tmp_path)
    _force(monkeypatch, "1", "2")
    sent = _transport(monkeypatch, DRAFT, ConnectionRefusedError(), {"2": EDIT["2"]})
    trace = {}
    out = _run(source, cfg, trace=trace)
    assert trace["selective_review"]["skip_categories"] == ["network"]
    assert "review_incomplete" not in trace
    assert out.read_text(encoding="utf-8-sig") == _subtitle([DRAFT["1"], EDIT["2"]])
    assert _run(source, cfg).read_bytes() == out.read_bytes() and len(sent) == 3


def test_primary_quota_keeps_primary_fallback_policy(tmp_path, monkeypatch):
    source, cfg = _fixture(tmp_path, fallback_providers=["openai"])
    _force(monkeypatch)
    sent = _transport(monkeypatch, 402, DRAFT)
    out = _run(source, cfg)
    assert [host for host, _ in sent] == ["openrouter.ai", "api.openai.com"]
    assert out.read_text(encoding="utf-8-sig") == _subtitle(DRAFT.values())


@pytest.mark.parametrize("stage", ["primary", "review", "quality-backup"])
def test_free_internal_fallback_stops_only_on_optional_review_quota(tmp_path, monkeypatch, stage):
    source, cfg = _fixture(tmp_path)
    _force(monkeypatch, *([] if stage == "primary" else ["1", "2"]))
    sent = []
    draft = {SOURCE["1"]: "اصعد الدرج.", SOURCE["2"]: "أغلق النوافذ."}
    google, memory_host = "translate.googleapis.com", "api.mymemory.translated.net"

    def send(request, *, timeout):
        text, = parse_qs(urlsplit(request.full_url).query)["q"]
        sent.append((request.host, text))
        if len(sent) == {"primary": 1, "review": 3, "quality-backup": 4}[stage]:
            raise HTTPError(request.full_url, 402, "offline", {}, io.BytesIO(b"{}"))
        answer = text if stage == "quality-backup" and len(sent) == 3 else draft[text]
        payload = [[[answer]]] if request.host == google else {"responseData": {"translatedText": answer}}
        return io.BytesIO(json.dumps(payload).encode())

    monkeypatch.setattr(http, "open_provider_request", send)
    trace = {}
    out = core.translate_subtitle_file(source, "en", "ar", "free", cfg, trace=trace, progress=lambda _: None)
    expected = [(google, SOURCE["1"]), (google, SOURCE["2"])]
    if stage == "primary":
        expected.insert(1, (memory_host, SOURCE["1"]))
    else:
        expected.append((google, SOURCE["1"]))
        if stage == "quality-backup":
            expected.append((memory_host, SOURCE["1"]))
            assert trace["review_incomplete"]["category"] == "quota"
    assert sent == expected
    assert ("review_incomplete" in trace) is (stage != "primary")
    assert all(text in out.read_text(encoding="utf-8-sig") for text in draft.values())


@pytest.mark.parametrize("failure", ["missing", "unresolved", "repair", "final-check", "cancel", "full", "denied"])
def test_failed_local_requirements_never_publish_or_report_success(tmp_path, monkeypatch, failure):
    source, cfg = _fixture(tmp_path)
    _force(monkeypatch, "1")
    sent = _transport(monkeypatch, DRAFT, 402)
    translate = core.translate_units

    def damage(units, *args, **kwargs):
        mapping = translate(units, *args, **kwargs)
        if failure == "missing":
            mapping.pop("2")
        elif failure == "unresolved":
            kwargs["usage"].unresolved_cue_ids.append("2")
        elif failure == "repair":
            mapping["2"] += "\ufffd"
        return mapping

    def fail_publication(*args, **kwargs):
        raise PermissionError("forbidden") if failure == "denied" else OSError("full")

    def cancel():
        if failure == "cancel" and len(sent) == 2:
            raise control.JobStopped("cancelled")

    def final_check(doc, output, intended, target_language, general, trace, result, **kwargs):
        result.errors.append("damaged final layout")
        result.ok = False
        return output

    monkeypatch.setattr(core, "translate_units", damage)
    if failure in {"full", "denied"}:
        monkeypatch.setattr(publication, "promote", fail_publication)
    if failure == "final-check":
        monkeypatch.setattr(core, "finalize_output", final_check)
    expected = {"cancel": control.JobStopped, "full": OSError, "denied": PermissionError}.get(failure, RuntimeError)
    trace, messages = {}, []
    with publication.collect() as evidence, control.controlled(cancel):
        with pytest.raises(expected) as caught:
            _run(source, cfg, trace=trace, progress=messages.append)
    if expected is RuntimeError:
        assert str(caught.value).startswith("Validation failed")
    assert len(sent) == 2 and list(tmp_path.glob("*.srt")) == [source]
    assert not evidence.paths and not evidence.warnings
    assert "review_incomplete" not in trace and not any(WARNING in line for line in messages)


@pytest.mark.parametrize("damaged", [
    "legacy", "count", "no-count", "missing-primary", "unknown-id", "bad-pass", "no-ordinary",
    "bad-state", "extra-key", "duplicate", "after-reservation",
])
def test_unverifiable_review_evidence_stops_before_overwrite_or_billing(tmp_path, monkeypatch, damaged):
    source, cfg = _fixture(tmp_path)
    _force(monkeypatch, "1")
    sent = _transport(monkeypatch, DRAFT, {"1": EDIT["1"]})
    out = _run(source, cfg)
    slot, saved = _saved(source)
    records = saved["context_metadata"]["review_outcomes"]
    if damaged == "legacy":
        saved.pop("contract_revision")
        saved["context_metadata"].pop("review_outcomes")
    elif damaged == "count":
        saved["review_cue_passes"] = 0
    elif damaged == "no-count":
        saved.pop("review_cue_passes")
    elif damaged == "missing-primary":
        saved["translations"].pop("2")
    elif damaged == "unknown-id":
        records[0]["id"] = "999"
    elif damaged == "bad-pass":
        records[0]["pass"] = "unchecked"
    elif damaged == "no-ordinary":
        records[0]["pass"] = "strict"
    elif damaged == "bad-state":
        records[0]["state"] = []
    elif damaged == "extra-key":
        records[0]["note"] = "untrusted metadata"
    elif damaged == "duplicate":
        records.append(records[0].copy())
        saved["review_cue_passes"] += 1
    elif damaged == "after-reservation":
        records[0]["state"] = "reserved"
        records.append({"id": "2", "pass": "ordinary", "state": "accepted"})
        saved["review_cue_passes"] += 1
    slot.write_text(json.dumps(saved), encoding="utf-8")
    before = slot.read_bytes()
    cfg.setdefault("_runtime", {})["retry_rejected_review"] = True
    estimate = _estimate(source, cfg)
    assert estimate["resume_blocked"] and "Resume stopped" in estimate["checkpoint_notice"]
    with pytest.raises(checkpoint.RetiredCheckpoint, match="Resume stopped"):
        _run(source, cfg)
    assert len(sent) == 2 and slot.read_bytes() == before
    assert set(tmp_path.glob("*.srt")) == {source, out}


@pytest.mark.parametrize("reservation", [True, False])
def test_unlimited_budget_still_respects_last_durable_reservation(tmp_path, monkeypatch, reservation):
    source, cfg = _fixture(tmp_path)
    _force(monkeypatch, "1", "2")
    sent = _transport(monkeypatch, DRAFT, {"1": EDIT["1"]}, {"2": EDIT["2"]})
    save = core.save_checkpoint
    original = OSError("synthetic progress error")

    def fail(*args, **kwargs):
        if kwargs["review_cue_passes"] == 2 and len(sent) == (2 if reservation else 3):
            raise original
        return save(*args, **kwargs)

    messages = []
    with monkeypatch.context() as patch:
        patch.setattr(core, "save_checkpoint", fail)
        with pytest.raises(OSError) as caught:
            _run(source, cfg, progress=messages.append)
    assert caught.value is original
    assert any("Check provider usage before resuming" in message for message in messages)
    assert not any(WARNING in message for message in messages)
    assert len(sent) == (2 if reservation else 3)
    _, saved = _saved(source)
    assert saved["translations"] == {**DRAFT, "1": EDIT["1"]}
    assert saved["review_cue_passes"] == (1 if reservation else 2)
    trace = {}
    out = _run(source, cfg, trace=trace, progress=lambda _: None)
    assert len(sent) == 3
    assert ("review_incomplete" in trace) is not reservation
    assert out.read_text(encoding="utf-8-sig") == _subtitle([EDIT["1"], EDIT["2"] if reservation else DRAFT["2"]])


def test_approved_memory_and_aliases_survive_review_stop_and_restart(tmp_path, monkeypatch):
    database = tmp_path / "memory.sqlite"
    # Removing alias 3 leaves a two-second gap between the two representatives.
    source, cfg = _fixture(tmp_path, translation_memory=str(database), character_name_style="off",
                           scene_hard_gap_seconds=3.0)
    source.write_text(_subtitle(["Keep walking."] * 4), encoding="utf-8")
    units = core.parse_subtitle_text(source.read_text(encoding="utf-8"), ".srt").units
    approved = "Continuez votre chemin."
    with memory.TranslationMemory(database) as store:
        key = memory.context_fingerprint(units, 0) + ":next"
        store.set_status(store.propose(units[0].text, approved, "en", "fr", key), "approved")
    _force(monkeypatch, "1", "4")
    primary = {"2": "Continue à marcher.", "4": "Poursuis ta route."}
    sent = _transport(monkeypatch, primary, RemoteDisconnected())
    expected = _subtitle([approved, primary["2"], primary["2"], primary["4"]])
    for _ in range(2):
        out = _run(source, cfg, progress=lambda _: None)
        assert out.read_text(encoding="utf-8-sig") == expected
    assert [[row["id"] for row in rows] for _, rows in sent] == [["2", "4"], ["4"]]
    with memory.TranslationMemory(database) as store:
        assert store.entries("approved")[0].use_count == 1
