"""Phase 23 Gate 2 (R1): existing-subtitle policy, one decision for preview and execution.

Every case is checked three ways: the Web GUI folder preview, the machine-client
folder inspect, and a real folder run. Existing files must never change.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from nyx_ai_translator import core
from nyx_ai_translator.agent.contracts import AgentAction, AgentRequest
from nyx_ai_translator.agent.service import AgentService
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.models import SubtitleTrack
from nyx_ai_translator.pipeline.qa import add_translator_note_to_output

TIMES = ["00:00:01,000 --> 00:00:03,000", "00:00:04,000 --> 00:00:06,000", "00:00:07,000 --> 00:00:09,000"]
ASS_TIMES = [("0:00:01.00", "0:00:03.00"), ("0:00:04.00", "0:00:06.00"), ("0:00:07.00", "0:00:09.00")]
ENGLISH = ["Where are you going tonight?", "I am going to the market with my brother.",
           "Please come back before the sun goes down."]
DOWNLOADED = ["إلى أين أنت ذاهب الليلة؟", "سأذهب إلى السوق مع أخي.", "أرجوك عد قبل غروب الشمس."]
NYX = ["إلى أين تذهب هذه الليلة؟", "أنا ذاهب إلى السوق مع أخي.", "من فضلك عد قبل أن تغرب الشمس."]
POLICIES = ("nyx-only", "any-valid", "never-skip")


def srt(lines):
    return "\n\n".join(f"{i}\n{t}\n{line}" for i, (t, line) in enumerate(zip(TIMES, lines), 1)) + "\n"


def ass(lines):
    head = ("[Script Info]\nScriptType: v4.00+\n\n[V4+ Styles]\nFormat: Name, Fontname, Fontsize\nStyle: Default,Arial,40\n\n"
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n")
    return head + "".join(f"Dialogue: 0,{a},{b},Default,,0,0,0,,{line}\n" for (a, b), line in zip(ASS_TIMES, lines))


def nyx(text, fmt, credit=False):
    if fmt == "srt" and not credit:  # Explicitly exercise historical hidden-marker outputs.
        from nyx_ai_translator.subtitles.credits import METADATA
        return "NOTE " + METADATA + "\n\n" + text
    return add_translator_note_to_output(text, fmt, visible=credit)


# name -> (input file, {neighbour file: content builder}, expected skip per policy, file skipped to)
def cases():
    return {
        "nothing": ("Ep.en.srt", {}, (False, False, False), None),
        "downloaded-only": ("Ep.en.srt", {"Ep.ar.srt": lambda: srt(DOWNLOADED)}, (False, True, False), "Ep.ar.srt"),
        "nyx-only": ("Ep.en.srt", {"Ep.ar.srt": lambda: nyx(srt(NYX), "srt")}, (True, True, False), "Ep.ar.srt"),
        "nyx-with-credit": ("Ep.en.srt", {"Ep.ar.srt": lambda: nyx(srt(NYX), "srt", True)}, (True, True, False), "Ep.ar.srt"),
        "both": ("Ep.en.srt", {"Ep.ar.srt": lambda: srt(DOWNLOADED), "Ep.ar.2.srt": lambda: nyx(srt(NYX), "srt")},
                 (True, True, False), "Ep.ar.2.srt"),
        "two-nyx": ("Ep.en.srt", {"Ep.ar.srt": lambda: nyx(srt(NYX), "srt"), "Ep.ar.2.srt": lambda: nyx(srt(DOWNLOADED), "srt")},
                    (True, True, False), "Ep.ar.2.srt"),  # the newest Nyx output
        "failed": ("Ep.en.srt", {"Ep.ar.failed.srt": lambda: nyx(srt(NYX), "srt")}, (False, False, False), None),
        "partial": ("Ep.en.srt", {"Ep.ar.partial.srt": lambda: nyx(srt(NYX), "srt")}, (False, False, False), None),
        "empty": ("Ep.en.srt", {"Ep.ar.srt": lambda: ""}, (False, False, False), None),
        "wrong-language": ("Ep.en.srt", {"Ep.ar.srt": lambda: srt(ENGLISH)}, (False, False, False), None),
        "other-episode": ("Ep.en.srt", {"Other.ar.srt": lambda: nyx(srt(NYX), "srt")}, (False, False, False), None),
        "nyx-incomplete": ("Ep.en.srt", {"Ep.ar.srt": lambda: nyx(srt(NYX[:2]), "srt")}, (False, False, False), None),
        "ass-downloaded": ("Ep.en.ass", {"Ep.ar.ass": lambda: ass(DOWNLOADED)}, (False, True, False), "Ep.ar.ass"),
        "ass-nyx": ("Ep.en.ass", {"Ep.ar.ass": lambda: nyx(ass(NYX), "ass")}, (True, True, False), "Ep.ar.ass"),
        "ass-both": ("Ep.en.ass", {"Ep.ar.ass": lambda: ass(DOWNLOADED), "Ep.ar.2.ass": lambda: nyx(ass(NYX), "ass")},
                     (True, True, False), "Ep.ar.2.ass"),
        "video-downloaded": ("Ep.mkv", {"Ep.ar.srt": lambda: srt(DOWNLOADED)}, (False, True, False), "Ep.ar.srt"),
        "video-nyx": ("Ep.mkv", {"Ep.ar.ass": lambda: nyx(ass(NYX), "ass")}, (True, True, False), "Ep.ar.ass"),
        "video-both": ("Ep.mkv", {"Ep.ar.srt": lambda: srt(DOWNLOADED), "Ep.ar.2.srt": lambda: nyx(srt(NYX), "srt")},
                       (True, True, False), "Ep.ar.2.srt"),
    }


def build(folder: Path, name: str) -> tuple[Path, dict[str, str]]:
    source_name, neighbours, _expected, _path = cases()[name]
    folder.mkdir(parents=True)
    source = folder / source_name
    if source.suffix == ".mkv":
        source.write_bytes(b"not a real video; tracks are mocked")
    else:
        source.write_text(srt(ENGLISH) if source.suffix == ".srt" else ass(ENGLISH), encoding="utf-8")
    for offset, (file_name, content) in enumerate(neighbours.items()):
        path = folder / file_name
        path.write_text(content(), encoding="utf-8-sig")
        os.utime(path, (1_700_000_000 + offset, 1_700_000_000 + offset))  # later files are newer
    return source, hashes(folder)


def hashes(folder: Path) -> dict[str, str]:
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.iterdir() if p.is_file()}


@pytest.fixture
def fake_translation(monkeypatch):
    """Folder runs write a Nyx output with the real naming and overwrite rules, no provider."""
    calls: list[tuple[Path, bool]] = []

    def translate_input_file(input_path, _source, target, _provider, _cfg, *, overwrite=False, **_kw):
        calls.append((input_path, overwrite))
        ext = input_path.suffix.lower() if input_path.suffix.lower() in core.SUPPORTED_SUBTITLES else ".srt"
        out = core.make_output_path(input_path, target, ext, overwrite=overwrite)
        text = srt(NYX) if ext == ".srt" else ass(NYX)
        core.write_subtitle_text(out, nyx(text, ext.lstrip(".")))
        return out

    monkeypatch.setattr(core, "translate_input_file", translate_input_file)
    monkeypatch.setattr(core, "ffprobe_subtitle_tracks", lambda _p: [SubtitleTrack(2, 0, 3, "subrip", "eng", "English")])
    return calls


def run_folder(folder: Path, policy: str, overwrite_policy: str = "never"):
    return core.translate_folder(folder, "en", "ar", "free", core.default_config(), run_dir=folder.parent / f"runs-{folder.name}",
                                 overwrite_policy=overwrite_policy, existing_subtitles=policy)


@pytest.mark.parametrize("name", list(cases()))
@pytest.mark.parametrize("policy", POLICIES)
def test_preview_inspect_and_run_agree_and_never_touch_existing_files(tmp_path, fake_translation, name, policy):
    folder = tmp_path / name
    source, before = build(folder, name)
    _src, _n, expected, skipped_to = cases()[name]
    skip = expected[POLICIES.index(policy)]

    decision = core.existing_subtitle_decision(
        source, "ar", source.suffix if source.suffix in core.SUPPORTED_SUBTITLES else None, policy)
    assert decision.skip is skip, decision.reason
    assert (decision.path.name if decision.path else None) == (skipped_to if skip else None)
    if policy == "nyx-only" and name in {"nyx-only", "nyx-incomplete", "downloaded-only"}:
        expected_reason = {
            "nyx-only": "SubNyx output already exists",
            "nyx-incomplete": "earlier SubNyx output is incomplete; translating again",
            "downloaded-only": "no complete SubNyx output; SubNyx adds its own file beside",
        }
        assert decision.reason.startswith(expected_reason[name])
        assert decision.as_dict()["policy"] == "nyx-only" and "nyx_outputs" in decision.as_dict()

    # Web GUI preview: the JS sends skip_existing = policy != never-skip.
    app = create_app(session_token="r1", config_loader=core.default_config)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        preview = client.post("/api/folders/discover", json={
            "path": str(folder), "target_language": "ar",
            "skip_existing": policy != "never-skip", "existing_subtitles": policy,
        }).json()
    item = next(i for i in preview["items"] if i["name"] == source.name)
    assert (item["status"] == "skipped-existing") is skip, item
    assert item["existing"]["reason"] == decision.reason

    # Machine clients (agent CLI / MCP inspect).
    inspected = AgentService(config_loader=core.default_config, allowed_roots=[tmp_path]).execute(AgentRequest(
        action=AgentAction.INSPECT,
        payload={"input_path": str(folder), "target_language": "ar", "existing_subtitles": policy}))[0].result
    row = next(r for r in inspected["existing_subtitles"]["decisions"] if Path(r["path"]).name == source.name)
    assert row["skip"] is skip and row["reason"] == decision.reason

    # Execution.
    results = run_folder(folder, policy)
    assert [r.status for r in results] == (["skipped-existing"] if skip else ["completed"])
    assert len(fake_translation) == (0 if skip else 1)
    after = hashes(folder)
    assert {k: v for k, v in after.items() if k in before} == before  # nothing existing changed
    new = sorted(set(after) - set(before))
    assert new == ([] if skip else [results[0].output_path.name])


def test_nyx_only_rerun_beside_a_downloaded_subtitle_makes_zero_calls(tmp_path, fake_translation):
    folder = tmp_path / "rerun"
    build(folder, "downloaded-only")
    first = run_folder(folder, "nyx-only")
    assert [r.status for r in first] == ["completed"] and first[0].output_path.name == "Ep.ar.2.srt"
    for _ in range(2):
        again = run_folder(folder, "nyx-only")
        assert [r.status for r in again] == ["skipped-existing"]
        assert again[0].output_path.name == "Ep.ar.2.srt"
    assert len(fake_translation) == 1
    assert sorted(p.name for p in folder.iterdir()) == ["Ep.ar.2.srt", "Ep.ar.srt", "Ep.en.srt"]


def test_overwrite_never_replaces_a_downloaded_subtitle(tmp_path, fake_translation):
    folder = tmp_path / "overwrite"
    _source, before = build(folder, "downloaded-only")
    results = run_folder(folder, "never-skip", overwrite_policy="always")
    assert results[0].output_path.name == "Ep.ar.2.srt"
    assert fake_translation[0][1] is False  # overwrite refused because a downloaded file is there
    assert hashes(folder)["Ep.ar.srt"] == before["Ep.ar.srt"]


def test_folder_overwrite_does_not_trust_a_marker_alone(tmp_path, fake_translation):
    folder = tmp_path / "overwrite-own"
    _, before = build(folder, "nyx-only")
    results = run_folder(folder, "never-skip", overwrite_policy="always")
    assert results[0].output_path.name == "Ep.ar.2.srt" and fake_translation[0][1] is False
    assert hashes(folder)["Ep.ar.srt"] == before["Ep.ar.srt"]


def test_default_policy_is_nyx_only_everywhere():
    from nyx_ai_translator.gui.contracts import GuiJobSpec
    import inspect
    assert core.DEFAULT_EXISTING_SUBTITLE_POLICY == "nyx-only"
    assert inspect.signature(core.translate_folder).parameters["existing_subtitles"].default == "nyx-only"
    assert GuiJobSpec.from_mapping({"input_path": "x"}).existing_subtitles == "nyx-only"
    html = (Path(core.__file__).parent / "gui" / "static" / "index.html").read_text(encoding="utf-8")
    assert '<option value="nyx-only" selected>' in html
    with pytest.raises(ValueError):
        core.existing_subtitle_decision(Path("x.en.srt"), "ar", ".srt", "skip-everything")


@pytest.mark.parametrize(("policy", "status"), [("nyx-only", "completed"), ("any-valid", "skipped-existing")])
def test_gui_and_machine_jobs_apply_the_policy_through_the_real_folder_runner(tmp_path, fake_translation, policy, status):
    import time

    from nyx_ai_translator.gui.contracts import GuiJobSpec
    from nyx_ai_translator.gui.jobs import GuiJobService

    folder = tmp_path / "job"
    source, before = build(folder, "downloaded-only")
    service = GuiJobService(core.default_config, db_path=tmp_path / "jobs.sqlite3")
    try:
        job = service.submit(GuiJobSpec.from_mapping({  # the shape MCP nyx_start_translation sends
            "input_mode": "folder", "input_path": str(folder), "provider": "free", "target_languages": ["ar"],
            "selected_inputs": [str(source)], "existing_subtitles": policy, "report_json": False,
        }))
        deadline = time.time() + 10
        while (done := service.get(job.id).public())["state"] not in {"completed", "completed-with-warnings", "failed"}:
            assert time.time() < deadline, done["state"]
            time.sleep(0.05)
    finally:
        service.shutdown()
    assert [r["status"] for r in done["batch_results"]] == [status]
    assert len(fake_translation) == (1 if status == "completed" else 0)
    assert hashes(folder)["Ep.ar.srt"] == before["Ep.ar.srt"]


def test_machine_cli_passes_the_policy_for_start_and_inspect():
    from nyx_ai_translator.agent import cli
    from nyx_ai_translator.agent.security import AgentPathPolicy

    policy = AgentPathPolicy([])

    start = cli._request_from_args(cli._parser().parse_args(
        ["start", "--input", "folder", "--to", "ar", "--existing-subtitles", "any-valid"]), policy)
    assert start.payload["existing_subtitles"] == "any-valid"
    inspect_request = cli._request_from_args(cli._parser().parse_args(
        ["inspect", "--input", "folder", "--to", "ar", "--existing-subtitles", "never-skip"]), policy)
    assert inspect_request.payload["target_language"] == "ar"
    assert inspect_request.payload["existing_subtitles"] == "never-skip"
