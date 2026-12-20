"""Gate 3 disclosure checks use synthetic ten-cue inputs and offline transports."""
import json
from io import BytesIO
from pathlib import Path
from urllib.parse import unquote_plus, urlsplit
from unittest.mock import Mock

from fastapi.testclient import TestClient
import pytest

from nyx_ai_translator import cli, core, credentials
from nyx_ai_translator.agent.service import AgentService
from nyx_ai_translator.gui.contracts import GuiJobSpec
from nyx_ai_translator.gui.jobs import GuiJobService
from nyx_ai_translator.pipeline import memory, preparation
from nyx_ai_translator.pipeline.cue_evidence import speaker_label
from nyx_ai_translator.pipeline.listener import listener_evidence
from nyx_ai_translator.projects import cast, series
from nyx_ai_translator.projects.store import ProjectStore
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.pipeline.context import ContextState
from nyx_ai_translator.pipeline.privacy import build_privacy_receipt
from nyx_ai_translator.reports.bilingual import BilingualReview
from phase31_support import FIXTURES, estimate_guard, record_provider_requests
from phase31b_gate5_support import repo_work, root as root, sample
from test_phase14_gate1_credentials import FakeStore


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "config")
    monkeypatch.setattr(core, "load_config", core.default_config)
    monkeypatch.setattr(credentials, "default_store", FakeStore)
    monkeypatch.setattr(credentials, "_SESSION_CREDENTIALS", {})


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "PrivateFilename.en.srt"
    path.write_bytes((FIXTURES / "ten.srt").read_bytes())
    return path


def preview(path, cfg, **options):
    with estimate_guard():
        app = create_app(config_loader=lambda: cfg, job_db_path=path.parent / "gui.db")
        with TestClient(app, base_url="http://127.0.0.1") as client:
            client.get("/")
            response = client.post("/api/estimate", json={"input_path": str(path), **options})
            assert response.status_code == 200, response.text
            return response.json()


def test_i9_full_review_after_reuse(source, tmp_path):
    cfg = core.default_config()
    cfg["general"].update(full_review=True, glossary_analysis="ai")
    receipt = preview(source, cfg, provider="ollama", full_review=True, glossary_analysis="ai")["privacy_receipt"]
    assert receipt["network_transfer"] and receipt["full_review_destination"] == "OpenRouter"
    assert receipt["review_scope"] == "all"
    assert receipt.get("full_review_cues") == 10
    assert receipt["glossary_analysis_cues"] == 10


def test_i9_conditional_drafts_and_span_alignment(source):
    cfg = core.default_config()
    receipt = preview(source, cfg, provider="openrouter", quality="refined",
                      style_profile="netflix-arabic", shorten_long_dialogue=True)["privacy_receipt"]
    assert receipt.get("shortening_candidate_cues") == 10
    assert "alignment_spans" in receipt and receipt["may_send_drafts"]


def test_i125_context_nfo_cast(source):
    context = source.with_suffix(".txt")
    context.write_text("PrivateContext", encoding="utf8")
    source.with_suffix(".nfo").write_text("<movie><title>PrivateTitle</title></movie>", encoding="utf8")
    result = preview(source, core.default_config(), provider="openrouter", context_file=str(context),
                     nfo_context=True, cast=[{"name": "Mira", "gender": "female"}])
    receipt = result["privacy_receipt"]
    assert receipt["context_characters"] >= len("PrivateContext")
    assert receipt["media_metadata_fields"] == ["title"]
    assert receipt["cast_cues"] >= 1
    assert all(item not in json.dumps(result) for item in ("Private", "Mira", "Beacon-SRT"))


@pytest.mark.parametrize("field", ["Name", "Actor", "VTT"])
def test_private_speaker_never_reaches_prompt_or_neighbors(field):
    suffix = ".vtt" if field == "VTT" else ".ass"
    text = (FIXTURES / ("ten" + suffix)).read_text(encoding="utf8")
    text = text.replace(", Name,", f", {field},").replace(",Actor1,", ",Private note SECRET,")
    text = text.replace("<v Alice>", "<v Private note SECRET>")
    units = core.parse_subtitle_text(text, suffix).units
    index = next(i for i, u in enumerate(units) if "SECRET" in u.tags.get("__speaker__", ""))
    context = ContextState(mode="nearby", document_units=units)
    current = core.translation_prompt([units[index]], "en", "ar", context_state=context)
    adjacent = core.translation_prompt([units[index + 1]], "en", "ar", context_state=context)
    assert "SECRET" not in str((current, adjacent))
    assert "SECRET" in units[index].tags["__speaker__"]
    assert not build_privacy_receipt("openrouter", [units[index]], core.default_config()).speaker_context_cues


def test_bilingual_private_speaker(tmp_path):
    text = (FIXTURES / "ten.ass").read_text(encoding="utf8").replace(",Actor1,", ",Private note SECRET,")
    source, draft = tmp_path / "source.ass", tmp_path / "draft.ass"
    for path in (source, draft):
        path.write_text(text, encoding="utf8")
    review = BilingualReview(tmp_path / "review.sqlite", source, draft)
    assert "SECRET" not in str(review.packet())


def test_mixed_route_summary_and_authentication():
    cfg = core.default_config()
    cfg["general"]["review_provider"] = "openrouter"
    receipt = build_privacy_receipt("ollama", [], cfg)
    assert "sent to this computer" not in receipt.summary()
    assert "provider credentials" not in receipt.remains_local
    assert "OpenRouter" in receipt.summary()


def test_machine_receipt_and_pending_extraction(source):
    with estimate_guard():
        estimate = core.estimate_file(source)
    assert "privacy_receipt" in estimate
    movie = source.with_suffix(".mkv")
    movie.touch()
    pending = preview(movie, core.default_config(), provider="ollama", full_review=True)
    assert pending["status"] == "pending-extraction"
    assert pending["privacy_receipt"]["network_transfer"]
    assert pending["privacy_receipt"]["pending_files"] == 1


def test_same_preparation_across_interfaces(source, tmp_path, capsys):
    context = tmp_path / "context.txt"
    context.write_text("SharedContext", encoding="utf8")
    options = dict(provider="openrouter", source_language="en", target_languages=["ar", "fr"],
                   context_file=str(context), context_memory="nearby", estimate_only=True)
    gui = preview(source, core.default_config(), **options)
    payload = dict(input_path=str(source), **options)
    forbidden = Mock(side_effect=AssertionError("unexpected translation"))
    service = AgentService(config_loader=core.default_config, translator=forbidden)
    with estimate_guard():
        assert cli.main(["--estimate-only", "--subtitle", str(source), "--from", "en", "--to", "ar",
                         "--targets", "fr", "--provider", "openrouter", "--context-memory", "nearby",
                         "--context-file", str(context)]) == 0
        direct = json.loads(capsys.readouterr().out.removeprefix("estimate: "))
        sync = service._estimate(payload, core.default_config(), None)
        jobs = GuiJobService(core.default_config, forbidden, db_path=tmp_path / "jobs.db", recover_interrupted=False)
        try:
            job = jobs.submit(GuiJobSpec.from_mapping(payload), enqueue=False)
            durable = jobs.run_pending(job.id).usage["estimate"]
        finally:
            jobs.shutdown()
    forbidden.assert_not_called()
    assert gui["privacy_receipt"]["context_characters"] == len("SharedContext")
    assert set(gui["target_receipts"]) == {"ar", "fr"}
    for result in (direct, sync, durable):
        for key in ("privacy_receipt", "target_receipts"):
            assert json.loads(json.dumps(result[key])) == gui[key]


def test_series_project_job_cast_and_target_terms(source, tmp_path):
    store = ProjectStore.create(tmp_path, "Atlas")
    rows = [{"name": "Mira", "gender": "female"}]
    cast.review_sheet(store, rows, cast.review_sheet(store, rows)["approval"])
    series.save_cast("Atlas", {"cast": [{"name": "Noor", "gender": "female"}]})
    series.save_glossary("Atlas", {"Sunrise": "شروق"}, source="en", target="ar")
    sheet = tmp_path / "cast.csv"
    sheet.write_text("name,gender\nLina,female\n", encoding="utf8")
    def snapshot():
        return {p: p.read_bytes() for directory in (store.path, series.series_root())
                for p in directory.rglob("*") if p.is_file()}
    before = snapshot()
    rows = preview(source, core.default_config(), source_language="en", target_languages=["ar", "fr"],
                   provider="openrouter", project_path=str(store.path), series_memory=True, show_name="Atlas",
                   cast_file=str(sheet))["target_receipts"]
    assert snapshot() == before
    assert rows["ar"]["cast_cues"] == 3
    assert rows["ar"]["matched_glossary_terms"] == 1
    assert rows["fr"]["matched_glossary_terms"] == 0
    assert not any(term in str(rows) for term in ("Sunrise", "Lina", "Mira", "Noor"))


def plain_ten(source):
    text = source.read_text(encoding="utf8")
    import re
    text = re.sub(r"Beacon-SRT-(\d+).*", r"Dialogue \1", text.replace("North\nجنوب", "North"))
    source.write_text(text, encoding="utf8")
    return core.parse_subtitle_text(text, ".srt").units


def test_memory_all_hits_no_mutation_and_dedup(source, tmp_path):
    units = plain_ten(source)
    path = tmp_path / "tm.sqlite"
    with memory.TranslationMemory(path) as db:
        for i, u in enumerate(units):
            db.set_status(db.propose(u.text, "Draft", "en", "ar", memory.context_fingerprint(units, i)), "approved")
    before = path.read_bytes()
    receipt = preview(source, core.default_config(), provider="openrouter", source_language="en",
                      translation_memory=str(path), character_name_style="off", glossary_analysis="ai",
                      full_review=True, style_profile="netflix-arabic", shorten_long_dialogue=True)["privacy_receipt"]
    assert path.read_bytes() == before
    assert receipt["memory_hits"] == receipt["full_review_cues"] == receipt["glossary_analysis_cues"] == 10
    assert receipt["shortening_candidate_cues"] == 10 and receipt["subtitle_text_units"] == 0
    text = source.read_text(encoding="utf8")
    for i in (5, 6, 7):
        text = text.replace(f"Dialogue {i}", f"Dialogue {i-4}")
    source.write_text(text, encoding="utf8")
    receipt = preview(source, core.default_config(), provider="openrouter", source_language="en")["privacy_receipt"]
    assert receipt["duplicate_cues"] == 1 and receipt["subtitle_text_units"] == 9


def checkpoint_preview(root, monkeypatch):
    path = root / "ten.srt"
    path.write_bytes((FIXTURES / path.name).read_bytes())
    plain_ten(path)
    cfg = core.default_config()
    cfg["providers"]["ollama"]["enabled"] = True
    cfg["general"]["batch_token_budget"] = 700
    cfg["_runtime"] = {"explicit_quality_controls": ["batch_token_budget"]}
    monkeypatch.setattr(core, "translate_units", lambda units, *a, **kw: {u.id: "ترجمة " + u.id for u in units})
    checks = Mock(wraps=core.publication.protected_path)
    monkeypatch.setattr(core.publication, "protected_path", checks)
    original = path.read_bytes()
    output = core.translate_subtitle_file(path, "en", "ar", "ollama", cfg, resume=True, checkpoint_dir=root)
    protected = [call.args[1] for call in checks.call_args_list if call.args[0] == output]
    assert len(protected) >= 2  # both candidate selection and commit recheck
    assert all(sum(item is path for item in paths) == 1 for paths in protected)
    assert path.read_bytes() == original
    media = root / "ten.mkv"
    assert core._protected_inputs(path, media, cfg)[:2] == (path, media)
    before = {p: p.read_bytes() for p in root.iterdir() if p.is_file()}
    with estimate_guard():
        result = core.estimate_file(path, provider="ollama", cfg=cfg, source_language="en",
                                    batch_token_budget=700, resume=True, checkpoint_dir=root)
    assert {p: p.read_bytes() for p in root.iterdir() if p.is_file()} == before
    assert result["privacy_receipt"]["checkpoint_hits"] == 10
    assert result["components"]["translation_requests"] == 0


def test_checkpoint_preview(tmp_path, monkeypatch):
    checkpoint_preview(tmp_path, monkeypatch)


@pytest.mark.skipif(Path(__file__).resolve().drive.upper() != "F:", reason="F: repository volume")
def test_checkpoint_preview_on_repo_drive(monkeypatch):
    with repo_work() as work:
        checkpoint_preview(Path(work), monkeypatch)


def test_label_rules_and_listener(source):
    for name in ("ليلى", "François", "山田", "Guard 2", "Anne-Marie"):
        assert speaker_label(" " + name + " ") == name
    for name in ("Note: edit", "SFX", "A" * 65, "a@example.test", "www.example.test", "https://example.test",
                 "Mira\u202e", "Mira{tag}", "<i>Sam", "Translator note", "TODO_change", "ملاحظة خاصة"):
        assert not speaker_label(name)
    units = plain_ten(source)
    units[0].text, units[1].text, units[2].text = "Ms. Mira, hi!", "Come on.", "You are right."
    units[1].tags["__speaker__"], units[2].tags["__speaker__"] = "Mira", "Sam"
    assert listener_evidence(units, "en", "ar")[units[2].id]["previous_speaker"] == "Mira"
    units[1].tags["__speaker__"] = "Private note"
    assert listener_evidence(units, "en", "ar") == {}


class Recorded(BaseException):
    """Stop at the first real request builder output, before any response handling."""


@pytest.fixture
def route(tmp_path):
    path = tmp_path / "PrivateFilename.ass"
    text = (FIXTURES / "ten.ass").read_text(encoding="utf8").replace(",Actor1,", ",Private note SECRET,")
    path.write_text(text, encoding="utf8")
    cfg = core.default_config()
    cfg["providers"]["openrouter"].update(enabled=True, api_key="synthetic-auth", model="test/model")
    cfg["general"].update(character_name_style="off", cast=[{"name": "UnmatchedCast", "gender": "male"}])
    return path, core.parse_subtitle_text(text, ".ass"), cfg


def assert_clean(data):
    for hidden in ("PrivateFilename", "Hidden-ASS", "Note-ASS", "Veil-ASS", "7381 9274", "0:00:01.00",
                   "SECRET", "UnmatchedCast", "synthetic-auth", "\\an8"):
        assert hidden not in data


def recorded_body(action):
    def stop(request):
        if request.full_url.endswith("/endpoints"):
            return BytesIO(b'{"data":{"endpoints":[{"tag":"test","context_length":8192,"pricing":{"prompt":"0.000001","completion":"0.000001"}}]}}')
        raise Recorded()
    with record_provider_requests(stop) as requests, pytest.raises(Recorded):
        action()
    request = requests[-1]
    assert request.full_url == "https://openrouter.ai/api/v1/chat/completions"
    assert request.get_header("Authorization") == "Bearer synthetic-auth"
    for req in requests:
        assert_clean(req.full_url + str([(k, v) for k, v in req.header_items() if k.lower() != "authorization"]))
    body = json.dumps(json.loads(request.data), ensure_ascii=False)
    assert_clean(body)
    return body


def test_preview_matches_recorded_translation(route):
    path, _, cfg = route
    cfg["general"].update(context="ContextBeacon", nfo_context=True,
                          cast=[*cfg["general"]["cast"], {"name": "Mira", "gender": "female"}])
    path.with_suffix(".nfo").write_text("<movie><title>TitleBeacon</title></movie>", encoding="utf8")
    with estimate_guard():
        receipt = core.estimate_file(path, cfg=cfg, source_language="en", provider="openrouter")["privacy_receipt"]
    trace = {}
    body = recorded_body(lambda: core.translate_subtitle_file(path, "en", "ar", "openrouter", cfg, trace=trace))
    for key in ("network_transfer", "speaker_context_cues", "cast_cues", "media_metadata_fields",
                "context_characters", "authentication_providers", "subtitle_text_units"):
        assert trace["privacy_receipt"][key] == receipt[key]
    assert receipt["authentication_providers"] == ("openrouter",)
    assert receipt["cast_cues"] and receipt["speaker_context_cues"]
    assert all(marker in body for marker in ("ContextBeacon", "TitleBeacon", "Mira", "Actor2", "Beacon-ASS"))


@pytest.mark.parametrize("stage", ["best", "full", "manual", "glossary", "shortening", "repair", "review", "cast"])
def test_auxiliary_transmissions(stage, route, tmp_path):
    from nyx_ai_translator.gui import series_api
    from nyx_ai_translator.pipeline.best_review import run_full_review
    from nyx_ai_translator.providers.glossary_analysis import analyze_glossary_with_provider
    from nyx_ai_translator.reports.review_dispatch import review_step, openrouter_sender

    path, doc, cfg = route
    draft = tmp_path / "draft.ass"
    draft.write_text(path.read_text(encoding="utf8").replace("Beacon-ASS", "DraftBeacon"), encoding="utf8")
    unit = next(u for u in doc.units if "Beacon-ASS-1 " in u.text)
    if stage in {"full", "best"}:
        body = recorded_body(lambda: run_full_review(path, draft, cfg, source_language="auto",
                                                     target_language="ar", mode=stage, ledger_dir=tmp_path))
    elif stage == "manual":
        review = BilingualReview(tmp_path / "manual.sqlite", path, draft)
        body = recorded_body(lambda: review_step(review, model="test/model", max_requests=1, token_budget=100_000,
                                                 sender_factory=lambda: openrouter_sender(cfg)))
    elif stage == "glossary":
        body = recorded_body(lambda: analyze_glossary_with_provider(doc.units, "ar", "openrouter", cfg,
                                                                  json_http=core.json_http))
    elif stage == "shortening":
        unit = next(u for u in doc.units if "Beacon-ASS-2 " in u.text)
        body = recorded_body(lambda: core.shorten_long_dialogue(doc, {unit.id: "DraftBeacon " * 20},
                                                                "en", "ar", "openrouter", cfg))
    elif stage == "cast":
        body = recorded_body(lambda: series_api.draft_cast(series_api._subtitle_lines(path),
                                                           series_api._openrouter_ask(cfg, "test/model", .10)))
    else:
        request = core.retry_unit(unit, "DraftBeacon", strict=stage == "repair")
        body = recorded_body(lambda: core.translate_chunk([request], "en", "ar", "openrouter", cfg))
    assert "Beacon-ASS" in body
    assert ("DraftBeacon" in body) == (stage not in {"glossary", "cast"})


def test_alignment_and_agent_exchange(route, tmp_path):
    from nyx_ai_translator.agent.exchange import AgentExchangePending, AgentTranslationExchange
    from nyx_ai_translator.pipeline.quality import quality_settings
    path, doc, cfg = route
    # A non-emphasis styling span takes the separate alignment path.
    path.write_text(path.read_text(encoding="utf8").replace(r"{\i1}", r"{\c&H0000FF&}").replace(
        r"{\i0}", r"{\c}"), encoding="utf8")
    doc = core.parse_subtitle_text(path.read_text(encoding="utf8"), ".ass")
    with estimate_guard():
        receipt = core.estimate_file(path, provider="openrouter", source_language="en", cfg=cfg,
                                     quality="refined")["privacy_receipt"]
    spans, _ = preparation.alignment_requests(doc, set(), quality_settings("refined"), "openrouter", "off")
    assert receipt["alignment_spans"] == len(spans) > 0
    assert "Café" in recorded_body(lambda: core.translate_chunk(spans, "en", "ar", "openrouter", cfg))
    db = tmp_path / "agent.db"
    cfg["_runtime"] = {"agent_exchange": {"job_id": "ten", "db_path": db}, "agent_exchange_park_on_pending": True}
    with AgentTranslationExchange(db) as exchange:
        exchange.register_job("ten")
        with record_provider_requests(None) as sent, pytest.raises(AgentExchangePending):
            core.translate_agent_assisted(doc.units, "en", "ar", cfg)
        data = str(exchange.next_batch("ten").public())
    assert not sent and "Beacon-ASS" in data and "Actor2" in data
    assert_clean(data)


def test_free_fallback_and_non_dialogue_requests(route):
    from nyx_ai_translator.providers import discovery, http, self_test
    _, doc, cfg = route
    unit = next(u for u in doc.units if "Beacon-ASS-1 " in u.text)
    with record_provider_requests(lambda req: BytesIO(b'{"responseData":{"translatedText":"sample"}}')) as calls:
        core.translate_free([unit], "en", "fr")
    assert [urlsplit(req.full_url).hostname for req in calls] == ["translate.googleapis.com", "api.mymemory.translated.net"]
    for req in calls:
        assert not req.get_header("Authorization") and "Beacon-ASS" in req.full_url
        assert_clean(unquote_plus(req.full_url))
    with record_provider_requests(lambda req: BytesIO(b'{"data":[]}')) as calls:
        discovery.discover_models("openrouter", cfg, json_get=http.json_get)
    assert len(calls) == 1 and "/models?" in calls[0].full_url and not calls[0].data
    assert calls[0].get_header("Authorization") == "Bearer synthetic-auth"
    assert "Beacon" not in recorded_body(lambda: self_test.run_provider_transaction("openrouter", cfg, core.translate_units))


def test_authorized_ocr_component_request_contains_no_translation_data(tmp_path, monkeypatch):
    from nyx_ai_translator.ocr import components
    spec = components.model_spec("eng")
    stop = Mock(side_effect=Recorded)
    with record_provider_requests(None) as calls, pytest.raises(Recorded):
        monkeypatch.setattr(components.urllib.request, "urlopen", stop)
        components.download_component(spec, tmp_path / spec.name, allow_download=True)
    req = stop.call_args.args[0]
    assert not calls and req.full_url == spec.url and not req.data and not req.get_header("Authorization")
    assert_clean(str(req.header_items()) + req.full_url)


@pytest.mark.parametrize("extra", [{"review_provider": "openrouter"}, {"fallback_providers": ["openrouter"]}])
def test_mixed_route_does_not_promise_zero_fee(source, extra):
    result = preview(source, core.default_config(), provider="local:ollama", quality="refined", **extra)
    assert result["privacy_receipt"]["network_transfer"]
    assert result["estimated_provider_fee"] is None


def test_explicit_backup_at_transport_boundary(route):
    from nyx_ai_translator.models import ProviderError
    _, doc, cfg = route
    cfg["providers"]["ollama"]["enabled"] = True
    cfg["general"]["fallback_providers"] = ["openrouter"]
    receipt = build_privacy_receipt("ollama", doc.units, cfg)
    assert receipt.network_transfer and receipt.fallback_destinations == ("OpenRouter",)

    def fail_then_stop(req):
        if urlsplit(req.full_url).hostname in {"127.0.0.1", "localhost"}:
            raise ProviderError("network", "simulated unavailable")
        raise Recorded()
    with record_provider_requests(fail_then_stop) as sent, pytest.raises(Recorded):
        core.translate_chunk(doc.units[:2], "en", "ar", "ollama", cfg)
    assert len(sent) == 2 and not sent[0].get_header("Authorization")
    assert sent[1].full_url == "https://openrouter.ai/api/v1/chat/completions"
    assert sent[1].get_header("Authorization") == "Bearer synthetic-auth"
    for req in sent:
        assert_clean(req.data.decode())
        assert "Beacon-ASS" in req.data.decode()


@pytest.mark.parametrize(("label", "expected"), [
    ("علی\u200cرضا", "علی\u200cرضا"), ("क्\u200dषमा", "क्\u200dषमा"),
    ("\u200fليلى\u200e", "ليلى"), ("Ed", "Ed"), ("ED", ""), ("op2", ""), ("TS", ""),
    ("pri\u200cvate note", ""), ("TO\u200dDO", ""), ("ed\u0000", ""), ("Rin\u202e", ""),
])
def test_speaker_spelling_and_screening(label, expected):
    unit = core.parse_subtitle_text((FIXTURES / "ten.ass").read_text(encoding="utf8"), ".ass").units[0]
    unit.tags["__speaker__"] = label
    assert speaker_label(label) == expected
    assert build_privacy_receipt("openrouter", [unit], core.default_config()).speaker_context_cues == bool(expected)
    assert unit.tags["__speaker__"] == label


@pytest.mark.parametrize("provider", ["custom_openai", "libretranslate"])
def test_optional_authentication_depends_on_key(provider):
    cfg = core.default_config()
    for key in ("", "synthetic-auth"):
        cfg["providers"][provider]["api_key"] = key
        receipt = build_privacy_receipt(provider, [], cfg, all_units=[]).as_dict()
        assert (provider in receipt["authentication_providers"]) == bool(key)
        assert "synthetic-auth" not in str(receipt)


@pytest.mark.parametrize("quality", ["best", "balanced"])
@pytest.mark.parametrize("glossary", ["ai", "off"])
def test_usage_includes_glossary_translation_and_best_once(root, monkeypatch, quality, glossary):
    source = sample(root)
    plain_ten(source)
    cfg = core.default_config()
    cfg["general"].update(default_quality=quality, full_review=True, glossary_analysis=glossary,
                          add_translator_note=False, request_interval=0)
    cfg["providers"]["openrouter"].update(enabled=True, api_key="synthetic-auth", model="test/model")
    calls = []

    def reply(url, payload, **kwargs):
        prompt = payload["messages"][-1]["content"]
        if "audiovisual terminology" in payload["messages"][0]["content"]:
            calls.append("glossary")
            content = []
        elif "Translate all subtitle text:\n" in prompt:
            calls.append("translation")
            items = json.loads(prompt.rsplit("Translate all subtitle text:\n", 1)[1])
            content = [{"id": item["id"], "text": "حوار " + item["text"].split()[-1]} for item in items]
        else:
            calls.append("review")
            packet = json.loads(prompt)
            content = {"snapshot": packet["snapshot"], "checked_ids": packet["ids"], "issues": [], "uncertain_ids": []}
        return {"choices": [{"message": {"content": json.dumps(content)}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 7, "total_tokens": 17,
                          "prompt_tokens_details": {"cached_tokens": 2}, "cost": 0.0001234}}

    monkeypatch.setattr(core, "json_http", reply)
    usage, trace, log = core.ProviderUsage(), {}, []
    with record_provider_requests(None) as transport:
        plan = core.estimate_file(source, cfg=cfg, provider="openrouter", source_language="en", targets=("ar",))
        assert not calls
        output = core.translate_subtitle_file(source, "en", "ar", "openrouter", cfg, resume=False,
                                              usage=usage, trace=trace, progress=log.append)
        assert not transport
    assert calls == (["glossary"] if glossary == "ai" else []) + ["translation", "review"]
    count = 3 if glossary == "ai" else 2
    assert plan["estimated_requests"] == count + plan["components"]["possible_semantic_review_requests"]
    assert trace["best_review"]["checked"] == 10
    totals, = [json.loads(line.removeprefix("usage: ")) for line in log if line.startswith("usage: ")]
    assert totals["request_count"] == totals["network_attempt_count"] == count
    assert totals["provider_request_counts"] == {"openrouter": count}
    assert totals["model"] == "mixed"
    assert (totals["prompt_tokens"], totals["completion_tokens"], totals["cached_tokens"]) == (10 * count, 7 * count, 2 * count)
    assert totals["total_tokens"] == 17 * count and totals["cost"] == pytest.approx(0.0001234 * count)
    assert totals == usage.as_dict()
    actual = trace["estimate_vs_actual"]["actual"]
    assert actual["requests"] == 1
    assert actual == dict(requests=1, input_tokens=10, output_tokens=7, cached_input_tokens=2, cached_input_share=0.2, cost=0.000123)
    assert "ocr_download_authorized" not in trace["privacy_receipt"]
    assert any("review usage" in line and "0.0001234" in line for line in log)
    again = core.run_full_review(source, output, cfg, source_language="en", target_language="ar", provider_usage=usage)
    assert again["requests"] == 0 and totals == usage.as_dict()


@pytest.mark.parametrize("separator,metadata,affected", [
    ("\u2028", "", True), (", ", "", True), (" ", "", False),
    (" ", "[Script Info]\nTitle: One\u2028Two\n[V4+ Styles]\nStyle: Default,Old\u2029Name\n", False),
    (" ", "Comment: One\x85Two\n", False),
    (" ", "Comment: One\u2028Dialogue: 0,0:00:00.10,0:00:00.50,Default,Old,fx\n", True),
])
def test_g1_checkpoint_parser_scope(tmp_path, monkeypatch, separator, metadata, affected):
    path = tmp_path / "input.en.ass"
    header = "[Events]\nFormat: Layer, Start, End, Style, Text, Effect\n"
    header = header + metadata if metadata.startswith("Comment:") else metadata + header
    path.write_bytes((header + "Dialogue: 0,0:00:01.00,0:00:03.00,Default,Before" + separator + "after,fx\n").encode())
    cfg = core.default_config()
    cfg["providers"]["ollama"]["enabled"] = True
    cfg["general"].update(add_translator_note=False, default_quality="fast")
    options = dict(resume=True, checkpoint_dir=tmp_path / "checkpoints")
    calls, notes = [], []

    def reply(units, *args, **kwargs):
        calls.append([u.id for u in units])
        return {u.id: "Bonjour." for u in units}

    def execute():
        return core.translate_subtitle_file(path, "en", "fr", "ollama", cfg, progress=notes.append, **options)

    def hits():
        with estimate_guard():
            estimate = core.estimate_file(path, provider="ollama", cfg=cfg, source_language="en",
                                          targets=("fr",), **options)
            if not estimate["privacy_receipt"]["checkpoint_hits"]:
                assert "charg" in estimate["note"].lower()
            return estimate["privacy_receipt"]["checkpoint_hits"]

    monkeypatch.setattr(core, "translate_units", reply)
    prepare = preparation.prepare_context

    def previous(*args, **kwargs):
        state, key, styled, names = prepare(*args, **kwargs)
        return state, key.replace(":physical-lines-v1", ""), styled, names

    with monkeypatch.context() as patch:
        patch.setattr(preparation, "prepare_context", previous)
        execute()
    slot, = options["checkpoint_dir"].glob("*.json")
    # A pre-G1 parser could see only the part before the separator.
    historical = json.loads(slot.read_bytes())
    historical["translations"]["1"] = "Previous."
    slot.write_bytes(json.dumps(historical).encode())
    old = slot.read_bytes()
    calls.clear()
    notes.clear()
    assert hits() == int(not affected)
    saved = execute()
    output = core.parse_subtitle_text(saved.read_bytes().decode("utf-8-sig"), ".ass")
    assert output.units[0].original_text == ("Bonjour." if affected else "Previous.")
    assert calls == ([["1"]] if affected else [])
    if affected:
        assert slot.read_bytes() == old and any("charg" in note.lower() for note in notes)
    assert hits() == 1
    calls.clear()
    execute()
    assert not calls
