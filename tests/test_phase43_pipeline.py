"""Per-target dialogue emphasis from request preparation to saved output. Offline only."""

import json
from unittest.mock import Mock

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.agent.jobs import AgentJobManager, _fingerprint
from nyx_ai_translator.providers.protocol import PAYLOAD_HEADER


@pytest.fixture
def job(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "config")
    path = tmp_path / "platform.en.srt"
    path.write_text(
        "1\n00:00:01,000 --> 00:00:04,000\n[Jan] The <i>train</i> arrived.\n\n"
        "2\n00:00:05,000 --> 00:00:08,000\nThe gate opened.\n", encoding="utf-8")
    cfg = core.default_config()
    cfg["providers"]["openrouter"].update(api_key="fixture")
    cfg["general"].update(request_interval=0, add_translator_note=False, confirmed_srt_speakers="Jan",
                          character_name_style="off", default_quality="refined")
    calls = []

    def send(url, payload, **kwargs):
        messages = payload["messages"]
        rows = json.loads(messages[-1]["content"].rsplit(PAYLOAD_HEADER, 1)[1])
        calls.append((messages[0]["content"], rows))
        answer = {"1": "Le train est arrivé.", "2": "La porte est ouverte."}
        if "source_emphasis" in rows[0]:
            answer["1"] += '\nNYX_STYLE_SPANS=["train"]'
        return {"choices": [{"message": {"content": json.dumps(answer)}}]}

    monkeypatch.setattr(core, "json_http", send)
    return path, cfg, calls


def translate(path, cfg):
    output = core.translate_subtitle_file(path, "en", "fr", "openrouter", cfg, overwrite=True, resume=True)
    saved = core.parse_subtitle_text(output.read_text(encoding="utf-8-sig"), ".srt")
    return [(u.id, u.original_text) for u in saved.units]


@pytest.mark.parametrize("mode,keep", [(None, False), ("remove", False), ("keep", True),
                                       ("automatic", True), ("off", True), ("emphasis", True)])
def test_request_and_saved_cues(job, mode, keep):
    path, cfg, calls = job
    source = path.read_bytes()
    assert cfg["general"]["rtl_inline_style_cleanup"] == "remove"
    if mode is None:
        del cfg["general"]["rtl_inline_style_cleanup"]
    else:
        cfg["general"]["rtl_inline_style_cleanup"] = mode
    noun = "<i>train</i>" if keep else "train"
    assert translate(path, cfg) == [("1", f"Le {noun} est arrivé."), ("2", "La porte est ouverte.")]
    assert path.read_bytes() == source
    [(instructions, rows)] = calls
    assert [(row["id"], row["text"]) for row in rows] == [
        ("1", "The train arrived."), ("2", "The gate opened.")]
    assert rows[0]["speaker"] == "Jan"
    assert rows[0].get("source_emphasis") == (["train"] if keep else None)
    assert ("NYX_STYLE_SPANS" in instructions) == keep


def test_preview_prepares_each_target_independently(job, monkeypatch):
    path, cfg, calls = job
    cfg["general"]["rtl_inline_style_cleanup"] = "automatic"
    build, planned = core.translation_prompt, {}

    def capture(units, source, target, *args, **kwargs):
        prompt = build(units, source, target, *args, **kwargs)
        first = json.loads(prompt[-1]["content"].rsplit(PAYLOAD_HEADER, 1)[1])[0]
        planned[target] = (first["speaker"], first.get("source_emphasis"))
        return prompt

    monkeypatch.setattr(core, "translation_prompt", capture)
    core.estimate_file(path, cfg=cfg, provider="openrouter", source_language="en",
                       targets=("ar", "fa", "fr", "ar-Latn"))
    assert planned == {"ar": ("Jan", None), "fa": ("Jan", None),
                       "fr": ("Jan", ["train"]), "ar-Latn": ("Jan", ["train"])}
    assert not calls


def test_resume_requires_policy_and_effective_source(job, monkeypatch):
    from nyx_ai_translator.subtitles import emphasis

    path, cfg, calls = job
    cfg["general"]["rtl_inline_style_cleanup"] = "remove"
    plain = translate(path, cfg)
    slot = core.checkpoint_path_for(path, None, "fr")
    original = slot.read_bytes()
    assert core.load_checkpoint(slot)["input_sha256"] == core.file_sha256(path)

    def hits():
        estimate = core.estimate_file(path, cfg=cfg, provider="openrouter", source_language="en",
                                      targets=("fr",), resume=True)
        return estimate["privacy_receipt"]["checkpoint_hits"]

    assert hits() == 2
    cfg["general"]["rtl_inline_style_cleanup"] = "keep"
    assert hits() == 0
    styled = translate(path, cfg)
    assert styled != plain and hits() == 2
    cfg["general"]["rtl_inline_style_cleanup"] = "automatic"
    assert hits() == 0
    assert translate(path, cfg) == styled
    with monkeypatch.context() as changed:
        # Simulate another prepared source with the same input digest,
        # policy, visible text and sentence layout version.
        prepare = emphasis.prepare_document

        def revision(doc, target, mode):
            source = path.read_text(encoding="utf-8").replace("<i>", "<b>").replace("</i>", "</b>")
            return prepare(core.parse_subtitle_text(source, ".srt"), target, mode)

        changed.setattr(emphasis, "prepare_document", revision)
        assert hits() == 0
    cfg["general"]["rtl_inline_style_cleanup"] = "remove"
    assert hits() == 2 and slot.read_bytes() == original
    assert translate(path, cfg) == plain and len(calls) == 3


def test_durable_agent_distinguishes_new_and_replayed_omissions(job, tmp_path):
    path, _, calls = job
    payload = dict(input_path=str(path), quality="fast", provider="free", target_languages=["fr"])
    launch = Mock(return_value=-1)
    with AgentJobManager(db_path=tmp_path / "jobs.sqlite3", config_loader=core.default_config,
                         worker_launcher=launch) as jobs:
        explicit = dict(payload, rtl_inline_style_cleanup="off")
        old, _ = jobs.start(explicit, idempotency_key="before")
        with jobs._db:
            jobs._db.execute("UPDATE agent_idempotency SET fingerprint=? WHERE job_id=?",
                             (_fingerprint(old.spec), old.id))
        replay, reused = jobs.start(payload, idempotency_key="before")
        assert reused and replay.id == old.id and replay.spec.rtl_inline_style_cleanup == "off"
        current, reused = jobs.start(payload, idempotency_key="new")
        assert not reused and current.spec.rtl_inline_style_cleanup == "remove"
        jobs.start(explicit, idempotency_key="explicit")
        with pytest.raises(ValueError, match="idempotency"):
            jobs.start(payload, idempotency_key="explicit")
        with pytest.raises(ValueError, match="idempotency"):
            jobs.start(dict(payload, rtl_inline_style_cleanup="remove"), idempotency_key="before")
        assert launch.call_count == 3 and not calls
