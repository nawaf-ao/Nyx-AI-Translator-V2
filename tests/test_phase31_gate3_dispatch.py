"""Exercise the public estimate entry points with provider dispatch blocked."""
import asyncio
import json
import platform
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi.testclient import TestClient
import pytest

from nyx_ai_translator import cli, core
from nyx_ai_translator.agent.contracts import AgentRequest
from nyx_ai_translator.agent.mcp_server import build_server
from nyx_ai_translator.agent.service import AgentService
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.gui.contracts import GuiJobSpec, JobState
from nyx_ai_translator.gui.jobs import GuiJobService
from phase31_support import FIXTURES, estimate_guard, source_hash
from test_phase10_agent_cli import _invoke


@pytest.fixture
def source(tmp_path, monkeypatch):
    platform.system()
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "settings")
    monkeypatch.setattr(core, "load_config", core.default_config)
    monkeypatch.setattr(core, "provider_setup_status", lambda *_: pytest.fail("readiness check"))
    folder = tmp_path / "inputs"
    folder.mkdir()
    path = folder / "ten.srt"
    shutil.copyfile(FIXTURES / path.name, path)
    before = source_hash(path)
    yield path
    assert source_hash(path) == before
    assert not (core.config_dir() / "agent-assisted.sqlite3").exists()


def _request(service, action, payload):
    request = AgentRequest(action=action, request_id="local", payload=payload)
    return _invoke(["--request", "-"], service=service, stdin_text=json.dumps(request.as_dict()))[:2]


def _preview(tmp_path):
    forbidden = Mock(side_effect=AssertionError("translation"))
    app = create_app(config_loader=core.default_config, job_db_path=tmp_path / "gui.db",
                     translator=forbidden, folder_translator=forbidden)
    return TestClient(app, base_url="http://127.0.0.1")


@pytest.mark.parametrize("suffix", ["srt", "ass", "ssa", "vtt"])
def test_cli_estimate_with_expensive_options(source, suffix, capsys):
    path = source.with_suffix("." + suffix)
    shutil.copyfile(FIXTURES / path.name, path)
    with estimate_guard():
        assert cli.main(["--estimate-only", "--subtitle", str(path), "--to", "ar",
                         "--provider", "agent:codex", "--full-review", "--review-provider", "openai",
                         "--reviewer-consent", "--glossary-analysis", "ai"]) == 0
    assert json.loads(capsys.readouterr().out.removeprefix("estimate: "))["units"] == 10


@pytest.mark.parametrize("provider", ["agent:codex", "openrouter", "local:ollama", "local:argos",
                                      "local:libretranslate", "local:openai-compatible"])
def test_agent_json_and_mcp_estimates_match(source, provider):
    payload = dict(input_path=str(source), provider=provider, source_language="en", estimate_only=True,
                   target_languages=["ar", "fr"], fallback_providers=["openai"])
    translator = Mock(side_effect=AssertionError("translation"))
    service = AgentService(config_loader=core.default_config, translator=translator)
    with estimate_guard():
        code, error = _request(service, "translate", payload)
        assert code == 2 and error["error"]["code"] == "invalid_input"
        code, response = _request(service, "estimate", payload)
        assert code == 0 and response["usage"]["provider_requests"] == 0
        assert response["result"]["units"] == 10 and response["result"]["target_count"] == 2
        _, structured = asyncio.run(build_server(lambda: service).call_tool(
            "nyx_estimate_translation", {"job": payload, "request_id": "local"},
        ))
        assert structured == response
    translator.assert_not_called()


def test_folder_preview_contains_selection_and_counts_pending(source, tmp_path):
    outside = tmp_path / "outside.srt"
    shutil.copyfile(source, outside)
    media = source.with_suffix(".mkv")
    media.touch()
    with estimate_guard(), _preview(tmp_path) as client:
        client.get("/")

        def preview(*paths):
            return client.post("/api/estimate", json={
                "input_path": str(source.parent), "input_mode": "folder",
                "selected_inputs": list(map(str, paths)), "target_languages": ["ar", "fr"],
                "prepare_embedded": True,
            })

        assert preview(outside).status_code == 400
        assert preview(source, source.parent / "missing.srt").status_code == 400
        mixed = preview(source, media).json()
        assert mixed["cues"] == 10 and mixed["target_count"] == 2 and mixed["unavailable_files"] == 1
        pending = preview(media).json()
        assert pending["status"] == "pending-extraction" and pending["unavailable_files"] == 1
        assert not list(tmp_path.rglob("manifest.sqlite3"))


@pytest.mark.parametrize("video", [False, True])
def test_explicit_preparation_only(source, tmp_path, monkeypatch, video):
    path = source.with_suffix(".mkv" if video else ".sup")
    path.touch()
    prepare = Mock(return_value=source if video else SimpleNamespace(artifacts={"source_srt": source}))
    monkeypatch.setattr(core, "ensure_embedded_dependencies", lambda **kw: None)
    monkeypatch.setattr(core, "ffprobe_subtitle_tracks", lambda _: [SimpleNamespace(kind="text")])
    monkeypatch.setattr(core, "extract_embedded_subtitle", prepare)
    monkeypatch.setattr("nyx_ai_translator.ocr.pipeline.run_native_pgs_ocr", prepare)
    payload = dict(input_path=str(path), track="0")
    with estimate_guard(), _preview(tmp_path) as client:
        client.get("/")
        data = dict(payload, input_mode="media" if video else "subtitle", ocr_enabled=True,
                    ocr_language="English", ocr_allow_download=False)
        assert client.post("/api/estimate", json=data).json()["status"] == "pending-extraction"
        prepare.assert_not_called()
        result = client.post("/api/estimate", json=dict(data, prepare_embedded=True)).json()
        assert result["cues"] == 10 and result["extracted_locally"]
        service = AgentService(config_loader=core.default_config)
        code, response = _request(service, "estimate", dict(
            payload, ocr={"enabled": True, "language": "English", "allow_download": False},
        ))
        assert code == 0 and response["result"]["units"] == 10
        args = ["--video", str(path), "--track", "0"] if video else [
            "--subtitle", str(path), "--ocr", "--ocr-language", "English", "--ocr-no-download",
        ]
        assert cli.main(["--estimate-only", *args]) == 0
        assert prepare.call_count == 3


@pytest.mark.parametrize("video", [False, True])
def test_invalid_source_never_falls_through(source, tmp_path, monkeypatch, video):
    path = tmp_path / ("missing.mkv" if video else "bad.srt")
    path.write_text("no subtitles", encoding="utf-8")
    monkeypatch.setattr(core, "ensure_embedded_dependencies", lambda **kw: None)
    monkeypatch.setattr(core, "ffprobe_subtitle_tracks", lambda _: [])
    with estimate_guard(), _preview(tmp_path) as client:
        client.get("/")
        assert cli.main(["--estimate-only", "--video" if video else "--subtitle", str(path)]) == 1
        payload = {"input_path": str(path)}
        assert client.post("/api/estimate", json=dict(payload, prepare_embedded=True)).status_code == 400
        code, error = _request(AgentService(config_loader=core.default_config), "estimate", payload)
        assert code == 2 and error["error"]["code"] == "invalid_input"


def test_regular_folder_translation_keeps_selected_inputs(source, tmp_path, monkeypatch):
    # This control submits a translation, so it must check the resolved default.
    readiness = Mock(return_value="no key required")
    monkeypatch.setattr(core, "provider_setup_status", readiness)
    folder = Mock(return_value=[SimpleNamespace(input_path=source, status="completed", detail="ok",
                                                output_path=tmp_path / "output.srt")])
    with estimate_guard() as guard:
        jobs = guard.manage_jobs(GuiJobService(core.default_config, db_path=tmp_path / "jobs.db",
                                               folder_translator=folder))
        job = jobs.submit(GuiJobSpec(input_mode="folder", input_path=str(source.parent),
                                     selected_inputs=(str(source),), provider="auto",
                                     estimate_cost=True, estimate_only=False), enqueue=False)
        readiness.assert_called_once()
        assert readiness.call_args.args[0] == "free"
        assert jobs.run_pending(job.id).state == JobState.COMPLETED
        folder.assert_called_once()
        assert folder.call_args.kwargs["include_paths"] == [source]


@pytest.mark.slow
def test_gui_estimate_button_uses_only_preview():
    source = (Path(__file__).parents[1] / "nyx_ai_translator/gui/static/nyx.js").read_text(encoding="utf-8")

    def function(name):
        start = source.rindex("\n", 0, source.index("function " + name + "(")) + 1
        return source[start:source.index("\n}", start) + 2]

    handlers = "\n".join(map(function, [
        "batchSizeError", "workspaceOcrPermissions", "readingOptions", "providerJobOptions", "updateFolderSelection", "renderFolderCount",
        "msg", "isolate", "renderEstimate", "refreshEstimate", "folderDiscoveryBody", "startTranslation",
        "submitTranslation", "jobStorage", "stopJobPoll", "jobSubmissionRejected",
    ]))
    assert 'jsonRequest("/api/estimate"' in handlers
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required to exercise the GUI handlers")
    script = handlers + r"""
const assert = require("node:assert/strict");
const elements = {}, calls = [];
const $ = id => elements[id] ??= {value:"", hidden:true, checked:false, children:[],
  setAttribute(){}, removeAttribute(){}, replaceChildren(){}, scrollIntoView(){}};
let savedSettings = null, activeMode = "folder", validatedPath = "", selectedPathInfo, translationBusy = false;
let prepareEmbeddedEstimate = false, estimateTimer, lastEstimate, changed = false, estimateRevision = 0;
let activeJobId, resetMessage, delayed;
let pollTimer, activeJobMayBill, displayedJob;
const localStorage = {setItem(){}}, promptValue = (id, fallback) => $(id).value || fallback;
function followJob(){}
let selection = ["/inputs/ten.srt"], folderDiscovery = [{path:selection[0]}];
let folderScan;
const selectedFolderPaths = () => selection, selectedMediaTrack = () => null;
const t = x => x, formatTokenCount = String, commaValues = () => [], parseCastSheet = () => [];
const selectedSceneGapSeconds = () => 0, optionalNumber = () => null;
const updateNameFallbackWarning = () => false, setTranslationBusy = b => translationBusy = b;
function sourceEncodingChoices(){} function scheduleEstimate(){} function renderPrivacyReceipt(){} function toast(){} function updateWorkerLimit(){}
function resetEstimate(message){resetMessage = message; lastEstimate = null}
async function validatePath(){
  validatedPath = $("#pathInput").value = "/inputs";
  folderScan = {path:validatedPath, body:folderDiscoveryBody(), lost:[]};
  if (changed) $("#estimateOnly").checked = false;
  return true;
}
async function jsonRequest(url, options){
  calls.push([url, JSON.parse(options.body)]);
  if (delayed) await delayed;
  return {status:"estimated", cues:10, target_count:1, components:{}, translation_batches_per_target:1};
}
(async () => {
  $("#estimateOnly").checked = true;
  $("#sourceLanguage").value = "auto";
  $("#targetLanguage").value = "ar";
  $("#trackSelect").value = "0";
  $("#batchTokens").value = "900";
  $("#pathInput").value = "inputs";
  updateFolderSelection();
  assert.equal($("#translateButton").textContent, "Estimate cost");
  for (const [mode, suffix] of [["folder",""], ["media",".mkv"], ["subtitle",".sup"]]){
    activeMode = mode;
    selectedPathInfo = {suffix};
    if (suffix) validatedPath = $("#pathInput").value = "/inputs/ten" + suffix;
    await startTranslation();
    assert.equal(translationBusy, false);
    assert.equal(calls.length, 1);
    const [url, body] = calls.pop();
    assert.equal(url, "/api/estimate");
    assert.equal(body.input_path, validatedPath);
    assert.equal(body.input_mode, mode);
    assert.equal(body.prepare_embedded, mode !== "folder");
    assert.deepEqual(body.selected_inputs, mode === "folder" ? selection : []);
    assert.equal(lastEstimate.cues, 10);
  }
  activeMode = "folder";
  validatedPath = $("#pathInput").value = "/inputs";
  let release;
  delayed = new Promise(resolve => {release = resolve});
  const older = refreshEstimate();
  assert.equal(calls.pop()[0], "/api/estimate");
  selection = [];
  await startTranslation();
  await refreshEstimate();
  release();
  await older;
  assert.equal(lastEstimate, null);
  assert.match(resetMessage, /Select at least one file/);
  selection = ["/inputs/ten.srt"];
  changed = true;
  validatedPath = "";
  await startTranslation();
  assert.equal(calls.length, 0);
  assert.equal(translationBusy, false);
  activeMode = "subtitle";
  selectedPathInfo = {suffix:".srt"};
  validatedPath = $("#pathInput").value = "/inputs/ten.srt";
  $("#contextFile").value = "/inputs/context.txt";
  $("#jobCastFile").value = "/inputs/cast.csv";
  $("#nfoContext").checked = $("#seriesMemory").checked = true;
  $("#translationMemory").value = "/inputs/memory.db";
  $("#reviewModel").value = "test/model";
  $("#folderResumeRun").value = "previous-run";
  await refreshEstimate();
  const [, preview] = calls.pop();
  assert.equal(preview.context_file, "/inputs/context.txt");
  assert.equal(preview.cast_file, "/inputs/cast.csv");
  assert.equal(preview.translation_memory, "/inputs/memory.db");
  assert.equal(preview.nfo_context && preview.series_memory, true);
  assert.equal(preview.review_model, "test/model");
  $("#estimateOnly").checked = true;
  await startTranslation();
  const [url, saved] = calls.pop();
  assert.equal(url, "/api/jobs");
  for (const key of Object.keys(providerJobOptions(["ar"]))) assert.deepEqual(preview[key], saved[key], key);
  assert.equal(saved.estimate_only, true);
  assert.equal(saved.estimate_cost, true);
  assert.equal(saved.resume_run, null);
  setTranslationBusy(false);
  activeMode = "folder";
  validatedPath = $("#pathInput").value = "/inputs";
  $("#estimateOnly").checked = false;
  $("#estimateCost").checked = true;
  await startTranslation();
  const [endpoint, translation] = calls.pop();
  assert.equal(endpoint, "/api/jobs");
  assert.equal(translation.estimate_only, false);
  assert.equal(translation.estimate_cost, true);
  assert.equal(translation.resume_run, "previous-run");
  assert.deepEqual(translation.selected_inputs, selection);
})().catch(error => {console.error(error);process.exitCode=1});
"""
    subprocess.run([node, "-"], input=script, text=True, encoding="utf-8", check=True, timeout=10)
