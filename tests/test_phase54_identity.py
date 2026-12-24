"""Primary reuse, durable output bindings and ambiguous progress. Offline only."""
import json

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.pipeline import batch_plan, checkpoint, control
from test_phase33_gate2 import fields, route as offline_route, rows

route = offline_route
PREFERENCES = {
    "default_report_json": False, "default_review_html": True, "default_review_csv": True,
    "default_artifact_directory": "reports", "overwrite_existing": True, "bilingual_output": True,
    "parallel": 2, "episode_workers": 3,
}


def _source(tmp_path, starts=(1, 2)):
    source = tmp_path / "platform.en.srt"
    replies = {f"Platform number {n}.": f"Quai numéro {n}." for n in range(1, len(starts) + 1)}
    source.write_text("".join(
        f"{n}\n00:00:{s:02},000 --> 00:00:{s+1:02},000\n{text}\n\n"
        for n, (s, text) in enumerate(zip(starts, replies, strict=True), 1)), encoding="utf-8")
    return source, replies


def _assert_layout(output, replies, bilingual):
    blocks = output.read_text("utf-8-sig").strip().split("\n\n")
    for n, (block, (source, reply)) in enumerate(zip(blocks, replies.items(), strict=True), 1):
        assert block.splitlines() == [
            str(n), f"00:00:{n:02},000 --> 00:00:{n+1:02},000",
            *([source] if bilingual else []), reply,
        ]


@pytest.mark.parametrize("change", [*PREFERENCES, "combined", "monolingual"])
def test_preference_changes_recompose_locally_without_new_primary(route, tmp_path, change):
    cfg, install, calls = route
    source, replies = _source(tmp_path)
    install(lambda req, n: rows([replies[text] for text in fields(req)["text"]]))
    general = cfg["general"]
    general["bilingual_output"] = change == "monolingual"

    def run():
        return core.translate_subtitle_file(source, "en", "fr", "deepl", cfg, resume=True)

    first = run()
    _assert_layout(first, replies, general["bilingual_output"])
    before = first.read_bytes()
    slot = checkpoint.checkpoint_path_for(source, None, "fr")
    original = checkpoint.load_checkpoint(slot)
    if change == "combined":
        general.update(PREFERENCES)
    elif change == "monolingual":
        general["bilingual_output"] = False
    else:
        general[change] = PREFERENCES[change]
    estimate = core.estimate_file(source, cfg=cfg, provider="deepl", source_language="en",
                                  targets=("fr",), resume=True)
    assert estimate["components"]["translation_requests"] == 0
    assert estimate["privacy_receipt"]["checkpoint_hits"] == 2
    result = run()
    assert [fields(req)["text"] for req in calls] == [list(replies)]
    assert all("context" not in fields(req) for req in calls)
    _assert_layout(result, replies, general["bilingual_output"])
    if not general["overwrite_existing"]:
        assert result != first and first.read_bytes() == before
    assert list(slot.parent.glob("*.json")) == [slot]
    assert checkpoint.load_checkpoint(slot)["contract_fingerprint"] == original["contract_fingerprint"]


def test_interrupted_primary_resumes_only_missing_batch_then_isolates_endpoint(route, tmp_path):
    cfg, install, calls = route
    source, replies = _source(tmp_path, (1, 2, 20, 21))

    def send(request, attempt):
        if attempt == 2:
            raise control.JobStopped()
        return rows([replies[text] for text in fields(request)["text"]])

    install(send)

    def run():
        return core.translate_subtitle_file(source, "en", "fr", "deepl", cfg, resume=True)

    with pytest.raises(control.JobStopped):
        run()
    cfg["general"].update(PREFERENCES)
    run()
    first, last = list(replies)[:2], list(replies)[2:]
    assert [fields(req)["text"] for req in calls] == [first, last, last]
    slot = checkpoint.checkpoint_path_for(source, None, "fr")
    assert list(slot.parent.glob("*.json")) == [slot]
    before = slot.read_bytes()
    cfg["providers"]["deepl"]["endpoint"] = "https://api.deepl.com/v2/translate"
    run()
    assert [fields(req)["text"] for req in calls[3:]] == [first, last]
    assert slot.read_bytes() == before and slot.with_name("2." + slot.name).is_file()


@pytest.mark.parametrize("provider", ["auto", "openrouter"])
def test_durable_and_retired_contracts_keep_layout_and_overwrite_bindings(provider):
    cfg = core.default_config()
    cfg["general"]["default_provider"] = "openrouter"
    args = cfg, provider, "en", "fr"
    work = checkpoint.translation_contract_fingerprint(*args)
    durable = checkpoint.resume_contract(*args)
    retired = checkpoint.resume_contract(*args, legacy=True)
    assert retired != durable
    for field in ("bilingual_output", "overwrite_existing"):
        cfg["general"][field] = True
        assert checkpoint.translation_contract_fingerprint(*args) == work
        assert checkpoint.resume_contract(*args) != durable
        assert checkpoint.resume_contract(*args, legacy=True) != retired
        cfg["general"][field] = False


# Synthetic records produced on the pinned Phase 53 build. Keep both original
# digests independent of the new normalization and of any fixture generator.
DEFAULT = "985f7501fd234097e06f0d975bf24f2d1985a1a77d33824f0c7b4d745fe17a19"
CUSTOM = "18ef6cb7c209a6781079d7e93ed6aa0b0035059bdc484f038f1404cc491b5ee7"


@pytest.fixture
def previous(tmp_path, monkeypatch):
    cfg = core.default_config()
    cfg["general"]["default_artifact_directory"] = "out"
    source = tmp_path / "Sample.en.srt"
    source.write_bytes(b"1\r\n00:00:04,000 --> 00:00:07,000\r\nThe train is ready.\r\n\r\n"
                       b"2\r\n00:00:08,000 --> 00:00:11,000\r\nPlease open the door.\r\n")
    slot = checkpoint.checkpoint_path_for(source, None, "ar")
    slot.parent.mkdir()
    state = {
        "schema_version": 3, "input_path": str(source),
        "input_sha256": "6acb9564c01aab1b73ca9d2bea44403c0699c77388f7b16749c620fdf3374f01",
        "source_language": "en", "target_language": "ar", "provider": "openrouter",
        "model": "openai/gpt-6-luna", "contract_fingerprint": CUSTOM,
        "context_fingerprint": "c6694d560214f2a705d9b2a31d03aa0b5567c06afc45a1da7adb8df856dea1f0",
        "translations": {"1": "القطار جاهز.", "2": "افتح الباب من فضلك."},
        "context_metadata": {"summaries": [], "terms": [], "history": {"exclude": []},
                             "rtl_inline_style_cleanup": "remove"},
        "review_cue_passes": 0,
    }
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "config")
    monkeypatch.setattr(core, "translate_units", lambda *a, **kw: pytest.fail("unexpected provider work"))
    return cfg, source, slot, state


def _write(slot, state):
    slot.write_text(json.dumps(state), encoding="utf-8")


@pytest.mark.parametrize("digest", [DEFAULT, CUSTOM])
def test_phase53_exact_or_default_is_upgraded_only_on_save(previous, digest):
    cfg, source, slot, state = previous
    _write(slot, dict(state, contract_fingerprint=digest))
    before = slot.read_bytes()
    estimate = core.estimate_file(source, cfg=cfg, provider="openrouter", source_language="en",
                                  targets=("ar",), resume=True)
    assert estimate["estimated_requests"] == 0 and slot.read_bytes() == before
    output = core.translate_subtitle_file(source, "en", "ar", "openrouter", cfg, resume=True)
    text = output.read_text("utf-8-sig")
    assert all(reply in text for reply in state["translations"].values())
    saved = checkpoint.load_checkpoint(slot)
    assert saved["schema_version"] == 3 and saved["contract_revision"] == 1
    assert saved["contract_fingerprint"] == DEFAULT and saved["translations"] == state["translations"]
    assert list(slot.parent.iterdir()) == [slot]


@pytest.mark.parametrize("case", ["partial", "tie", "gap"])
def test_verified_slots_prefer_complete_then_lowest_index(previous, case):
    cfg, source, slot, state = previous
    later = slot.with_name("8." + slot.name)
    if case != "gap":
        _write(slot, dict(state, translations=state["translations"] if case == "tie" else {"1": state["translations"]["1"]}))
    _write(later, dict(state, contract_fingerprint=DEFAULT))
    selected = slot if case == "tie" else later
    before = {p: p.read_bytes() for p in slot.parent.iterdir() if p != selected}
    core.translate_subtitle_file(source, "en", "ar", "openrouter", cfg, resume=True)
    assert checkpoint.load_checkpoint(selected)["contract_revision"] == 1
    assert {p: p.read_bytes() for p in slot.parent.iterdir() if p != selected} == before


def test_legacy_review_spend_cannot_be_hidden_by_a_matching_target(previous):
    cfg, source, slot, state = previous
    legacy = checkpoint.checkpoint_path_for(source)
    _write(legacy, dict(state, review_cue_passes=1))
    _write(slot, state)
    before = {p: p.read_bytes() for p in slot.parent.iterdir()}
    with pytest.raises(checkpoint.RetiredCheckpoint, match="without resume"):
        core.translate_subtitle_file(source, "en", "ar", "openrouter", cfg, resume=True)
    assert {p: p.read_bytes() for p in slot.parent.iterdir()} == before
    assert not list(source.parent.glob("*.ar*.srt"))


@pytest.mark.parametrize("opaque", [False, True])
def test_interrupted_fresh_run_supersedes_older_slots_only_after_save(route, tmp_path, opaque):
    cfg, install, calls = route
    source, replies = _source(tmp_path, (1, 2, 20, 21))
    first, last = list(replies)[:2], list(replies)[2:]

    def send(request, attempt):
        if attempt == 4:
            raise control.JobStopped()
        return rows([replies[text] for text in fields(request)["text"]])

    def run(settings):
        return core.translate_subtitle_file(source, "en", "fr", "deepl", settings, resume=True)

    install(send)
    run(cfg)
    preferred = checkpoint.checkpoint_path_for(source, None, "fr")
    previous = preferred.rename(preferred.with_name("5." + preferred.name))
    if opaque:
        old = checkpoint.load_checkpoint(previous)
        old.pop("contract_revision")
        _write(previous, dict(old, contract_fingerprint="e" * 64, review_cue_passes=1))
    before = previous.read_bytes()
    replies[first[0]] = "Voici le quai numéro 1."
    with pytest.raises(control.JobStopped):
        run({**cfg, "_runtime": {"fresh_translation": True}})
    fresh = preferred.with_name("6." + preferred.name)
    assert set(checkpoint.load_checkpoint(fresh)["translations"]) == {"1", "2"}
    for _ in range(2):
        text = run(cfg).read_text("utf-8-sig")
        assert all(reply in text for reply in replies.values())
        assert checkpoint.load_checkpoint(fresh)["context_metadata"]["fresh_start_slot"] == 6
    assert [fields(req)["text"] for req in calls] == [first, last, first, last, last]
    assert set(preferred.parent.iterdir()) == {previous, fresh} and previous.read_bytes() == before

    # A reservation in a later slot must still block an unsafe switch.
    saved = checkpoint.load_checkpoint(fresh)
    metadata = saved["context_metadata"]
    metadata.pop("fresh_start_slot")
    metadata["review_outcomes"] = [{"id": "1", "pass": "ordinary", "state": "reserved"}]
    _write(preferred.with_name("7." + preferred.name),
           dict(saved, review_cue_passes=1, translations={"1": replies[first[0]]}))
    with pytest.raises(checkpoint.RetiredCheckpoint):
        run(cfg)
    assert len(calls) == 5


@pytest.mark.parametrize("kind", ["wrong-slot", "boolean", "unmarked", "other-contract"])
def test_only_the_matching_contract_can_supersede_a_spent_record(previous, kind):
    cfg, source, slot, state = previous
    _write(slot, dict(state, contract_fingerprint="a" * 64, review_cue_passes=1))
    state.update(contract_revision=1, contract_fingerprint=DEFAULT)
    state["context_metadata"]["fresh_start_slot"] = {"wrong-slot": 3, "boolean": True}.get(kind, 2)
    if kind == "unmarked":
        state.pop("contract_revision")
    elif kind == "other-contract":
        state["contract_fingerprint"] = "b" * 64
    _write(slot.with_name("2." + slot.name), state)
    with pytest.raises(checkpoint.RetiredCheckpoint):
        core.translate_subtitle_file(source, "en", "ar", "openrouter", cfg, resume=True)


@pytest.mark.parametrize("field,value", [
    ("default_quality", "fast"), ("translation_style", "formal"), ("context", "A railway station."),
    ("rtl_inline_style_cleanup", "keep"), ("input_encoding", "cp1252"),
    ("translation_memory", "different.sqlite3"), ("review_provider", "openai"),
    ("fallback_providers", ["openai"]), ("confirmed_srt_speakers", "Traveler"),
])
def test_output_preferences_cannot_mask_translation_contract_changes(field, value):
    cfg = core.default_config()
    args = cfg, "openrouter", "en", "ar"
    baseline = checkpoint.translation_contract_fingerprint(*args)
    cfg["general"].update(PREFERENCES)
    cfg["general"][field] = value
    assert checkpoint.translation_contract_fingerprint(*args) != baseline


def test_migrated_legacy_review_history_can_advance(previous):
    cfg, source, slot, state = previous
    legacy = checkpoint.checkpoint_path_for(source)
    outcomes = [{"id": uid, "pass": "ordinary", "state": "accepted"} for uid in ("1", "2")]
    for target, count in ((legacy, 1), (slot, 2)):
        metadata = dict(state["context_metadata"], review_outcomes=outcomes[:count])
        _write(target, dict(state, review_cue_passes=count, context_metadata=metadata))
    before = legacy.read_bytes()
    core.translate_subtitle_file(source, "en", "ar", "openrouter", cfg, resume=True)
    saved = checkpoint.load_checkpoint(slot)
    assert saved["contract_fingerprint"] == DEFAULT and saved["review_cue_passes"] == 2
    assert set(slot.parent.iterdir()) == {legacy, slot}
    assert legacy.read_bytes() == before


@pytest.mark.parametrize("case", [
    "unknown", "conflict", "disjoint", "outstanding", "different-outcomes",
    "malformed-budget", "unknown-revision", "unresolved",
])
def test_unverifiable_or_conflicting_progress_blocks_before_any_target(previous, case):
    cfg, source, slot, state = previous
    first = dict(state, contract_fingerprint=DEFAULT)
    reservation = {"id": "1", "pass": "ordinary", "state": "reserved"}
    if case == "unknown":
        cfg["general"]["default_artifact_directory"] = "elsewhere"
    elif case == "conflict":
        first["translations"] = {"1": "لقد وصل القطار."}
    elif case == "disjoint":
        first["translations"] = {"1": state["translations"]["1"]}
        state["translations"] = {"2": state["translations"]["2"]}
    elif case in {"outstanding", "different-outcomes"}:
        first["review_cue_passes"] = 1
        first["context_metadata"] = {"review_outcomes": [reservation]}
        if case == "outstanding":
            first["translations"] = {"1": state["translations"]["1"]}
        else:
            state["review_cue_passes"] = 1
            state["context_metadata"] = {"review_outcomes": [dict(reservation, state="accepted")]}
    elif case == "malformed-budget":
        first["review_cue_passes"] = True
    elif case == "unknown-revision":
        first["contract_revision"] = 999
    else:
        first["context_metadata"] = {"unresolved_cue_ids": ["2"]}
    if case != "unknown":
        _write(slot.with_name("3." + slot.name), first)
    _write(slot, state)
    before = {p: p.read_bytes() for p in slot.parent.iterdir()}
    estimate = core.estimate_file(source, cfg=cfg, provider="openrouter", source_language="en",
                                  targets=("fr", "ar"), resume=True)
    assert estimate["resume_blocked"] and estimate["checkpoint_notice"] == checkpoint.AMBIGUOUS_NOTICE
    with pytest.raises(checkpoint.RetiredCheckpoint, match="without resume"):
        batch_plan.preflight_resume_targets(source, cfg, "openrouter", "en", ("fr", "ar"))
    with pytest.raises(checkpoint.RetiredCheckpoint, match="without resume"):
        core.translate_subtitle_file(source, "en", "ar", "openrouter", cfg, resume=True)
    assert {p: p.read_bytes() for p in slot.parent.iterdir()} == before
    assert not list(source.parent.glob("*.ar*.srt"))
