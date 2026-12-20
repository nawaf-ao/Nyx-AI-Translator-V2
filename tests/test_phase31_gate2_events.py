"""Exclusive JSONL output on isolated trees. The CLI always returns one validated envelope."""

from concurrent.futures import ThreadPoolExecutor
import io
import json
import os
from pathlib import Path
import stat
from threading import Barrier

import jsonschema
import pytest

from nyx_ai_translator import core
from nyx_ai_translator.agent.contracts import (
    AGENT_EVENT_SCHEMA, AgentEnvelope, AgentEvent, AgentExitCode, AgentStatus, load_agent_schema,
)
from nyx_ai_translator.agent.service import AgentDispatch, AgentService
from phase31_support import FIXTURES, estimate_guard
from test_phase10_agent_cli import _invoke
from test_phase31_gate0b_file_guards import link_directory


CANARY = "fictional event credential"
EVENT_SCHEMA = jsonschema.Draft202012Validator(load_agent_schema(AGENT_EVENT_SCHEMA))
COLLISION = {
    "code": "output_exists",
    "message": "The events file already exists. Choose a new events path.",
    "recoverable": False,
    "required_action": {"type": "choose_new_events_path"},
    "details": {},
}


@pytest.fixture
def service(tmp_path, monkeypatch):
    instance = AgentService(config_loader=lambda: {"providers": {"test": {"api_key": CANARY}}},
                            allowed_roots=[tmp_path])
    monkeypatch.setattr(instance, "execute", lambda *a, **kw: pytest.fail("unexpected service execution"))
    with estimate_guard():
        yield instance


def invoke(service, path, *args, stdin=""):
    return _invoke(["--events-jsonl", str(path), *(args or ("capabilities",))],
                   service=service, stdin_text=stdin)


def success(request):
    return AgentEnvelope(core.VERSION, AgentStatus.COMPLETED, request.request_id), AgentExitCode.SUCCESS


@pytest.mark.parametrize("existing", [True, False])
@pytest.mark.parametrize("bad", ["stdin", "file", "missing", "envelope", "identifier", "mixed", "batch", "source"])
def test_bad_request_precedes_destination_creation(tmp_path, service, existing, bad):
    path = tmp_path / "events"
    if existing:
        path.write_bytes(b"untouched")
    malformed = tmp_path / "bad.json"
    malformed.write_text("{", encoding="utf-8")
    args = {
        "stdin": ["--request", "-"],
        "file": ["--request", str(malformed)],
        "missing": ["inspect"],
        "envelope": ["--request", "-"],
        "identifier": ["--request-id", " ", "capabilities"],
        "mixed": ["--request", "-", "capabilities"],
        "batch": ["submit-agent-batch", "--job-id", "j", "--batch-id", "b", "--translations-json", "{"],
        "source": ["inspect", "--input", str(tmp_path / "missing.srt")],
    }[bad]
    stdin = {"stdin": "{", "envelope": '{"action":"capabilities","payload":[]}',
             "mixed": '{"action":"capabilities","payload":{}}'}.get(bad, "")
    code, result, _, _ = invoke(service, path, *args, stdin=stdin)
    assert code == 2 and result["error"]["code"] != "output_exists"
    if existing:
        assert path.read_bytes() == b"untouched"
    else:
        assert not path.exists()


@pytest.mark.parametrize("kind", ["arbitrary", "valid", "source", "hardlink", "request"])
def test_occupied_destinations_are_never_opened_for_writing(tmp_path, service, kind):
    source = tmp_path / "ten.srt"
    source.write_bytes((FIXTURES / "ten.srt").read_bytes())
    path = tmp_path / "events.jsonl"
    args = ["capabilities"]
    if kind == "valid":
        event = AgentEvent("old", 1, "progress", "running", "سابق", 1.0)
        path.write_text(event.json_line() + "\n", encoding="utf-8")
        EVENT_SCHEMA.validate(json.loads(path.read_text(encoding="utf-8")))
    elif kind == "request":
        path.write_text('{"schema_version":1,"action":"capabilities","payload":{}}', encoding="utf-8")
        args = ["--request", str(path)]
    elif kind in ("source", "hardlink"):
        if kind == "source":
            path = source
        else:
            path.hardlink_to(source)
        args = ["translate", "--input", str(source), "--overwrite"]
    else:
        path.write_bytes(b"\xff\x00private")
    original = path.read_bytes()
    code, result, _, stderr = invoke(service, path, "--request-id", "طلب", *args)
    assert code == 2 and result["status"] == "failed" and result["request_id"] == "طلب"
    assert result["error"] == COLLISION and stderr == ""
    assert path.read_bytes() == original and source.read_bytes() == (FIXTURES / "ten.srt").read_bytes()


def test_directory_and_unusable_parent_are_input_failures(tmp_path, service):
    file = tmp_path / "ordinary"
    file.write_bytes(b"keep")
    for path in (tmp_path, file / "events", ""):
        code, result, _, _ = invoke(service, path)
        assert code == 2 and result["error"]["code"] == "invalid_input"
    assert file.read_bytes() == b"keep"


@pytest.mark.parametrize("outside", [True, False])
def test_ancestor_alias_is_authorized_by_resolved_location(tmp_path, service, outside):
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    target = (tmp_path if outside else allowed) / "private"
    target.mkdir()
    redirect = allowed / "link"
    link_directory(target, redirect)
    restricted = AgentService(config_loader=dict, allowed_roots=[allowed])
    def execute(request, *, progress):
        progress("authorized")
        return success(request)

    restricted.execute = service.execute if outside else execute
    code, result, _, _ = invoke(restricted, redirect / "child" / "file.jsonl")
    if outside:
        assert code == 2 and not list(target.iterdir())
        assert result["error"]["code"] == "path_not_allowed"
        assert result["error"]["required_action"]["type"] == "choose_allowed_path"
    else:
        assert code == 0
        path = target / "child" / "file.jsonl"
        saved = path.read_bytes()
        assert json.loads(saved)["message"] == "authorized"
        restricted.execute = service.execute
        assert invoke(restricted, redirect / "child" / path.name)[1]["error"] == COLLISION
        assert path.read_bytes() == saved


def test_final_directory_link_is_refused_even_inside_root(tmp_path, service):
    target = tmp_path / "private"
    target.mkdir()
    link = tmp_path / "events.jsonl"
    link_directory(target, link)
    code, result, _, _ = invoke(service, link)
    assert code == 2 and result["error"]["code"] == "invalid_input"
    assert link.samefile(target) and not list(target.iterdir())


@pytest.mark.skipif(os.name != "nt", reason="Windows short names")
def test_short_name_parent_accepts_new_file_and_preserves_existing(tmp_path, service, monkeypatch):
    import ctypes

    folder = tmp_path / "Nyx temporary folder with a long profile name"
    folder.mkdir()
    short = ctypes.create_unicode_buffer(32768)
    size = ctypes.windll.kernel32.GetShortPathNameW(str(folder), short, len(short))
    if not 0 < size < len(short) or Path(short.value).name == folder.name:
        pytest.skip("8.3 names unavailable on this volume")
    alias = Path(short.value)
    assert alias.samefile(folder)

    def execute(request, *, progress):
        progress("short path")
        return success(request)

    monkeypatch.setattr(service, "execute", execute)
    assert invoke(service, alias / "run.jsonl")[0] == 0
    actual = folder / "run.jsonl"
    saved = actual.read_bytes()
    assert json.loads(saved)["message"] == "short path"
    assert invoke(service, alias / actual.name)[1]["error"] == COLLISION
    assert actual.read_bytes() == saved


def test_changed_canonical_parent_aborts_before_open(tmp_path, service, monkeypatch):
    folder = tmp_path / "logs"
    other = tmp_path / "other"
    other.mkdir()
    destination = folder / "events.jsonl"
    resolve = Path.resolve

    def changed(path, *args, **kwargs):
        if path == destination and folder.exists():
            return other / path.name
        return resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", changed)
    code, result, _, _ = invoke(service, destination)
    assert code == 2 and result["error"]["code"] == "invalid_input"
    assert not destination.exists() and not list(other.iterdir())


@pytest.mark.parametrize(("action", "name", "flags"), [
    ("translate", "episode.ar.srt", ["--overwrite"]),
    ("translate", "episode.ar.failed.srt", ["--overwrite"]),
    ("translate", "episode.fr.srt", ["--to", "ar", "--to", "fr"]),
    ("translate", "episode.ar.review.csv", ["--review-csv"]),
    ("start", "episode.ar.nyx-report.json", ["--report-json"]),
    ("start", "episode.en.nyx-report.json", ["--report-json", "--artifact-directory"]),
    ("translate", "episode.en.ar.review.csv", ["--review-csv", "--artifact-directory"]),
])
def test_planned_output_rejected_before_open_or_dispatch(tmp_path, service, action, name, flags):
    source = tmp_path / "episode.en.srt"
    original = (FIXTURES / "ten.srt").read_bytes()
    source.write_bytes(original)
    folder = tmp_path
    if "--artifact-directory" in flags:
        folder = tmp_path / "reports"
        flags = [*flags, str(folder)]
    event = folder / name
    code, result, _, _ = invoke(service, event, action, "--input", str(source), *flags)
    assert code == 2 and result["error"]["code"] == "invalid_input"
    assert "separate" in result["error"]["message"]
    assert not event.exists() and source.read_bytes() == original
    assert not (tmp_path / "reports").exists()


def test_numbered_output_alias_and_occupied_precedence(tmp_path, service):
    folder = tmp_path / "media"
    folder.mkdir()
    alias = tmp_path / "alias"
    link_directory(folder, alias)
    source = folder / "episode.en.srt"
    source.write_bytes((FIXTURES / "ten.srt").read_bytes())
    existing = folder / "episode.ar.srt"
    existing.write_bytes(b"keep")
    args = ["translate", "--input", str(source)]
    assert invoke(service, alias / existing.name, *args)[1]["error"] == COLLISION
    numbered = alias / "episode.ar.2.srt"
    code, result, _, _ = invoke(service, numbered, *args)
    assert code == 2 and result["error"]["code"] == "invalid_input"
    assert not numbered.exists() and existing.read_bytes() == b"keep"


def test_missing_request_file_is_invalid_input(tmp_path, service):
    event = tmp_path / "events.jsonl"
    code, result, _, _ = invoke(service, event, "--request", str(tmp_path / "missing.json"))
    assert code == 2 and result["error"]["code"] == "invalid_input"
    assert not event.exists()


def test_standalone_cli_loads_one_configuration_for_redaction_and_dispatch(tmp_path, service, monkeypatch):
    loads = []
    config = {"providers": {"test": {"api_key": CANARY}}}

    def load():
        loads.append(True)
        return config

    def dispatch(self, request, cfg, progress):
        assert cfg is config
        progress(CANARY)
        return AgentDispatch({}, [], {}, [])

    monkeypatch.setenv("NYX_AGENT_ALLOWED_ROOTS", str(tmp_path))
    monkeypatch.setattr(core, "load_config", load)
    monkeypatch.setattr(AgentService, "_dispatch", dispatch)
    event = tmp_path / "one.jsonl"
    code, _, stdout, stderr = invoke(None, event)
    assert code == 0 and len(loads) == 1
    assert CANARY not in stdout + stderr + event.read_text(encoding="utf-8")
    assert "[REDACTED]" in stderr


@pytest.mark.parametrize("name", ["episode.en.nyx-estimate.json", "reviewed.srt", "folder.ar.srt", "manifest.sqlite3"])
def test_other_declared_outputs_are_separate_from_events(tmp_path, service, name):
    source = tmp_path / "episode.en.srt"
    source.write_bytes((FIXTURES / "ten.srt").read_bytes())
    path = tmp_path / name
    payload = {"input_path": str(source)}
    action = "start"
    if name == "reviewed.srt":
        action = "review-edit"
        payload.update(operation="apply", output_path=str(path))
    elif name.endswith(".json"):
        payload.update(estimate_only=True, estimate_cost=True)
    else:
        payload.update(input_mode="folder", input_path=str(tmp_path), run_dir=str(tmp_path))
    request = json.dumps({"action": action, "schema_version": 1, "payload": payload})
    code, result, _, _ = invoke(service, path, "--request", "-", stdin=request)
    assert code == 2 and result["error"]["code"] == "invalid_input"
    assert not path.exists()


def test_distinct_event_file_in_media_directory_is_allowed(tmp_path, service, monkeypatch):
    source = tmp_path / "episode.en.srt"
    source.write_bytes((FIXTURES / "ten.srt").read_bytes())
    monkeypatch.setattr(service, "execute", lambda request, **kw: success(request))
    event = tmp_path / "other.json"
    assert invoke(service, event, "translate", "--input", str(source), "--report-json")[0] == 0
    assert event.is_file()


def test_dangling_link_cannot_create_its_target(tmp_path, service, monkeypatch):
    link, target = tmp_path / "link", tmp_path / "target"
    try:
        link.symlink_to(target)
    except OSError as exc:
        if getattr(exc, "winerror", None) != 1314:
            raise
        # Windows without symlink privileges. Also exercise a real directory
        # junction in the redirected-parent test above.
        lstat = Path.lstat

        def simulated(path):
            if path == link:
                return os.stat_result((stat.S_IFLNK,) + (0,) * 9)
            return lstat(path)

        monkeypatch.setattr(Path, "lstat", simulated)
    code, result, _, _ = invoke(service, link)
    assert code == 2 and result["error"]["code"] == "invalid_input"
    assert not target.exists()


def test_two_simultaneous_creators_only_dispatch_once(tmp_path, service, monkeypatch):
    path = tmp_path / "race.jsonl"
    barrier = Barrier(2, timeout=10)
    original_open = io.open
    called = []

    def simultaneous(p, mode="r", *args, **kwargs):
        if p == path and mode == "x":
            barrier.wait()
        return original_open(p, mode, *args, **kwargs)

    def execute(request, *, progress):
        called.append(request.request_id)
        progress("winner")
        return success(request)

    monkeypatch.setattr(io, "open", simultaneous)
    monkeypatch.setattr(service, "execute", execute)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda i: invoke(service, path, "capabilities", "--request-id", i), ["a", "b"]))
    winner, loser = sorted(results, key=lambda r: r[0])
    assert winner[0] == 0 and loser[0] == 2 and loser[1]["error"] == COLLISION
    assert called == [winner[1]["request_id"]]
    assert json.loads(path.read_text(encoding="utf-8"))["request_id"] == called[0]


def test_progress_is_ordered_flushed_and_redacted(tmp_path, service, monkeypatch):
    path = tmp_path / "new" / "تقدم.jsonl"
    messages = [f"عملية {i}" for i in range(80)]
    original_open = io.open
    opened = []

    def track(p, mode="r", *args, **kwargs):
        handle = original_open(p, mode, *args, **kwargs)
        if p == path and mode != "r":
            opened.append(handle)
        return handle

    def execute(request, *, progress):
        for seq in (1, 2):
            progress(f"خطوة {seq} {CANARY}")
            visible = path.read_text(encoding="utf-8").splitlines()
            assert len(visible) == seq and json.loads(visible[-1])["sequence"] == seq
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(progress, messages))
        return success(request)

    monkeypatch.setattr(io, "open", track)
    monkeypatch.setattr(service, "execute", execute)
    code, _, stdout, stderr = invoke(service, path, "capabilities", "--request-id", "اختبار")
    assert code == 0 and len(opened) == 1 and opened[0].closed
    wire = path.read_text(encoding="utf-8")
    assert CANARY not in wire + stderr + stdout and "[REDACTED]" in wire and "[REDACTED]" in stderr
    records = [json.loads(line) for line in wire.splitlines()]
    assert [r["sequence"] for r in records] == list(range(1, 83))
    assert [r["message"] for r in records] == stderr.splitlines()
    assert {r["message"] for r in records[2:]} == set(messages)
    for record in records:
        EVENT_SCHEMA.validate(record)
        assert record["request_id"] == "اختبار"


@pytest.mark.parametrize("failure", ["prepare", "callback", "write", "flush", "validation", "cancel"])
def test_exits_close_stream_and_keep_one_bounded_envelope(tmp_path, service, monkeypatch, failure):
    path = tmp_path / "events"
    opened = []
    original_open = io.open

    def fail(*args):
        raise OSError(CANARY + "x" * 4000)

    def track(p, mode="r", *args, **kwargs):
        if p == path and mode == "x" and failure == "prepare":
            fail()
        handle = original_open(p, mode, *args, **kwargs)
        if p == path and mode == "x":
            opened.append(handle)
            if failure in ("write", "flush"):
                setattr(handle, failure, fail)
        return handle

    def execute(request, *, progress):
        assert failure != "prepare"
        progress("" if failure == "validation" else "working")
        if failure == "cancel":
            return AgentEnvelope(core.VERSION, AgentStatus.CANCELLED, request.request_id), AgentExitCode.CANCELLED
        if failure == "callback":
            fail()
        pytest.fail("write or validation error was swallowed")

    monkeypatch.setattr(service, "execute", execute)
    monkeypatch.setattr(io, "open", track)
    code, result, stdout, stderr = invoke(service, path)
    assert CANARY not in stdout + stderr
    if failure == "prepare":
        assert not opened and not path.exists()
    else:
        assert len(opened) == 1 and opened[0].closed
    if failure == "cancel":
        assert code == 6 and result["status"] == "cancelled"
    else:
        assert code == 2 and len(result["error"]["message"]) <= 2000
