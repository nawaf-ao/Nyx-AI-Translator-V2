from copy import deepcopy
import pytest
from nyx_ai_translator.reports.bilingual import BilingualReview
from nyx_ai_translator import cli
from pathlib import Path


def case(tmp):
    a = tmp / "en.srt"
    b = tmp / "fr.srt"
    ledger = tmp / "local.sqlite"
    text = "1\n00:00:01,000 --> 00:00:03,000\nNow.\n\n2\n00:00:04,000 --> 00:00:05,000\nWait.\n"
    a.write_text(text, encoding="utf-8")
    b.write_text(
        text.replace("Now.", "Hier.").replace("Wait.", "Non."), encoding="utf-8"
    )
    return ledger, a, b


def answer(p):
    return dict(
        snapshot=p["snapshot"],
        checked_ids=p["ids"],
        issues=[
            dict(
                id=r["id"],
                category="meaning",
                source_quote=r["source"],
                reason="wrong meaning",
                replacement="Maintenant." if r["id"] == "1" else "Attends.",
                linked_ids=p["ids"],
            )
            for r in p["current"]
        ],
    )


def test_linked_resume_and_export(tmp_path):
    files = case(tmp_path)
    ledger = BilingualReview(*files)
    p = ledger.packet()
    a = answer(p)
    with pytest.raises(ValueError):
        ledger.export()
    assert ledger.record(p, a)["awaiting_decision"] == 2
    ledger = BilingualReview(*files)
    assert ledger.packet()["ids"] == []
    ledger.decide("2", "accept")
    assert all(r["decision"] == "accept" for r in ledger.record(p, a)["proposals"])
    assert "Maintenant." in ledger.export().read_text(encoding="utf-8-sig")
    assert "Hier." in files[2].read_text(encoding="utf-8-sig")
    ledger.decide("1", "reject")
    assert "Hier." in ledger.export().read_text(encoding="utf-8-sig")
    files[2].write_text("different draft", encoding="utf-8")
    with pytest.raises(ValueError):
        ledger.status()


@pytest.mark.parametrize(
    "fault",
    ["missing", "dup", "quote", "snapshot", "marker", "group", "outside", "packet"],
)
def test_bad_receipt_is_atomic(tmp_path, fault):
    ledger = BilingualReview(*case(tmp_path))
    p = ledger.packet()
    a = answer(p)
    if fault == "missing":
        a["checked_ids"] = ["1"]
    elif fault == "dup":
        a["issues"].append(deepcopy(a["issues"][0]))
    elif fault == "quote":
        a["issues"][1]["source_quote"] = "Yesterday!"
    elif fault == "snapshot":
        a["snapshot"] = "other"
    elif fault == "marker":
        a["issues"][1]["replacement"] = "{\\pos(12,43)}Attends."
    elif fault == "group":
        a["issues"].pop()
    elif fault == "outside":
        a["issues"][1]["id"] = "5"
    else:
        p["current"][0]["draft"] = "tampered"
    with pytest.raises(ValueError):
        ledger.record(p, a)
    assert ledger.status()["checked"] == 0


def test_uncertain_noop_and_cli(tmp_path, capsys):
    files = case(tmp_path)
    ledger = BilingualReview(*files)
    p = ledger.packet()
    a = answer(p)
    a.update(
        issues=[
            dict(a["issues"][0], linked_ids=["1"], replacement=p["current"][0]["draft"])
        ],
        uncertain_ids=["2"],
    )
    s = ledger.record(p, a)
    assert s["coverage_complete"] and not s["proposals"]
    # Owner decision 2026-12-05: an uncertain line keeps its draft without a click; export is not blocked.
    assert ledger.export().is_file()
    assert ledger.decide("2", "keep")["uncertain_kept"] == ["2"]
    assert ledger.export().is_file()
    args = [
        "bilingual-review",
        "--ledger",
        str(files[0]),
        "--source",
        str(files[1]),
        "--draft",
        str(files[2]),
        "status",
    ]
    assert cli.main(args) == 0 and '"checked": 2' in capsys.readouterr().out


def test_web_review_survives_reopen(tmp_path):
    from fastapi.testclient import TestClient
    from nyx_ai_translator import core
    from nyx_ai_translator.gui.app import create_app

    _, source, draft = case(tmp_path)
    paths = {"source_path": str(source), "output_path": str(draft)}
    app = create_app(
        session_token="test",
        config_loader=core.default_config,
        job_db_path=tmp_path / "jobs.sqlite",
    )
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.post("/api/review/open", json=paths).status_code == 403
        assert "Bilingual review with your agent" in client.get("/").text

        def reopened():
            rid = client.post("/api/review/open", json=paths).json()["review_id"]
            return f"/api/review/{rid}/bilingual"

        endpoint = reopened()
        packet = client.post(endpoint, json={"action": "packet"}).json()
        state = client.post(
            endpoint,
            json={"action": "record", "packet": packet, "response": answer(packet)},
        ).json()
        assert (
            state["awaiting_decision"] == 2
            and state["proposals"][0]["draft"] == "Hier."
        )
        endpoint = reopened()
        assert client.post(endpoint, json={"action": "status"}).json()["checked"] == 2
        assert (
            client.post(
                endpoint, json={"action": "decide", "id": "2", "decision": "accept"}
            ).json()["awaiting_decision"]
            == 0
        )
        exported = Path(client.post(endpoint, json={"action": "export"}).json()["path"])
        assert exported != draft and "Attends." in exported.read_text(
            encoding="utf-8-sig"
        )
        assert "Non." in draft.read_text(encoding="utf-8")


def test_nearby_context_cannot_be_substituted(tmp_path):
    ledger = BilingualReview(*case(tmp_path))
    packet = ledger.packet(limit=1)
    response = answer(packet)
    packet["neighbors"][0]["source"] = "A different speaker!"
    with pytest.raises(ValueError, match="neighboring context"):
        ledger.record(packet, response)
    assert ledger.status()["checked"] == 0


def test_player_decisions_bind_to_snapshot_and_track(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from nyx_ai_translator import core
    from nyx_ai_translator.gui.app import create_app
    from nyx_ai_translator.playback.discovery import DiscoveryResult
    from nyx_ai_translator.playback.proxy import MediaProbe

    _, source, draft = case(tmp_path)
    # Identical draft bytes at a different path must not count as the same track.
    original = core.add_translator_note_to_output(draft.read_text(), ".srt")
    draft.write_text(original, encoding="utf-8")
    other = tmp_path / "copy.srt"
    other.write_bytes(draft.read_bytes())
    media = tmp_path / "clip.mp4"
    media.touch()
    monkeypatch.setattr("nyx_ai_translator.playback.sessions.probe_media",
                        lambda _: MediaProbe("mp4", 6, 100, "h264", "aac", 320, 240))
    monkeypatch.setattr("nyx_ai_translator.playback.sessions.discover_subtitles",
                        lambda *_: DiscoveryResult([], None, "low", ""))
    app = create_app(session_token="test", config_loader=core.default_config,
                     job_db_path=tmp_path / "jobs.sqlite")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        def post(url, body):
            response = client.post(url, json=body)
            assert response.status_code == 200, response.text
            return response.json()
        rid = post("/api/review/open", {"source_path":str(source),"output_path":str(draft)})["review_id"]
        url = f"/api/review/{rid}/bilingual"
        packet = post(url, {"action":"packet"})
        post(url, {"action":"record","packet":packet,"response":answer(packet)})
        pid = post("/api/playback/open", {"media_path":str(media)})["session_id"]
        root = f"/api/playback/{pid}"
        def select(path):
            track = post(root+"/subtitles/add", {"path":str(path)})["track"]["id"]
            post(root+"/subtitles/select", {"track_id":track})
            return track
        wrong = select(other)
        base = {"playback_id":pid, "action":"playback-status", "track_id":wrong}
        assert client.post(url, json=base).status_code == 400
        track = select(draft)
        assert client.post(url, json=base).status_code == 400
        base["track_id"] = track
        state = post(url, base)
        found = state["findings"][1]
        assert found["linked_ids"] == ["1","2"]
        body = dict(base, action="playback-decide", snapshot=state["snapshot"],
                    id=found["id"],cue_id=found["cue_id"],decision="accept")
        for bad in [dict(body, snapshot="old"), dict(body, cue_id="wrong")]:
            assert client.post(url, json=bad).status_code == 400
        export = dict(base, action="playback-export", snapshot=state["snapshot"])
        assert client.post(url, json=export).status_code == 400
        assert post(url, body)["exportable"]
        ledger = BilingualReview(Path(state["ledger_path"]), source, draft)
        assert all(r["decision"] == "accept" for r in ledger.status()["proposals"])
        result = Path(post(url, export)["path"])
        assert "Attends." in result.read_text(encoding="utf-8-sig")
        assert original == draft.read_text(encoding="utf-8") and result != draft
        ledger.decide("1", "reject")
        assert all(r["decision"] == "reject" for r in post(url, base)["findings"])
        cue = found["cue_id"]
        assert client.patch(f"{root}/tracks/{track}/cues/{cue}",
                            json={"revision":0,"text":"autre"}).status_code == 200
        assert client.post(url, json=body).status_code == 400
        source.write_bytes(source.read_bytes()+b"\n")
        assert client.post(url, json=base).status_code == 400


def test_player_uncertain_is_not_a_proposal(tmp_path):
    from types import SimpleNamespace
    from nyx_ai_translator.reports.playback_findings import playback_action

    ledger = BilingualReview(*case(tmp_path))
    packet = ledger.packet()
    ledger.record(packet, dict(snapshot=packet["snapshot"], checked_ids=packet["ids"],
                               issues=[], uncertain_ids=["2"]))
    doc = SimpleNamespace(source_path=ledger.session.output_path,
                          source_fingerprint=ledger.session._input_hashes[1], dirty=False)
    player = SimpleNamespace(selected_id="draft", document=lambda _: doc)
    args = dict(track_id="draft", action="playback-status")
    state = playback_action(ledger, player, args)
    finding, = state["findings"]
    # Owner decision 2026-12-05: shown as optional, never blocks saving
    assert finding["replacement"] is None and finding["optional"] and state["exportable"]
    args.update(action="playback-decide", snapshot=state["snapshot"], id=finding["id"],
                cue_id=finding["cue_id"], decision="accept")
    with pytest.raises(ValueError, match="unknown proposal"):
        playback_action(ledger, player, args)
    state = playback_action(ledger, player, dict(args, decision="keep"))
    assert state["exportable"] and state["findings"][0]["decision"] == "keep"


def test_g1_bilingual_export_restores_protected_draft(tmp_path):
    files = case(tmp_path)
    original = files[2].read_text(encoding="utf-8").replace("Hier.", "<i>Hier.</i>\nSuite.")
    files[2].write_bytes(original.encode())
    ledger = BilingualReview(*files)
    packet = ledger.packet()
    proposal = answer(packet)
    proposal["issues"][0]["replacement"] = packet["current"][0]["draft"].replace("Hier.", "Maintenant.")
    ledger.record(packet, proposal)
    ledger.decide("1", "accept")
    assert ledger.export().read_bytes().decode("utf-8-sig") == original.replace("Hier.", "Maintenant.").replace("Non.", "Attends.")
