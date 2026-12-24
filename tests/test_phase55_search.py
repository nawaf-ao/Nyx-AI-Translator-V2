"""Search stored job paths and messages, before pagination, without matching private fields."""

import json
import time

from fastapi.testclient import TestClient
import pytest

from nyx_ai_translator import core
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.gui.contracts import GuiJobSpec, JobState
from nyx_ai_translator.gui.jobs import GuiJobService, JobRecord, MAX_HISTORY_PAGE_SIZE
from phase31_support import estimate_guard


def _add(jobs, job_id, path, message, *, provider="free", state=JobState.COMPLETED, archived=False):
    spec = GuiJobSpec(input_path=path, provider=provider, context="private-context")
    jobs._persist(JobRecord(str(job_id), spec, message=message, state=state, archived=archived,
                            created_at=time.time() + job_id, error="private-error"))


def _check(page, ids, *, total=None, pages=1):
    assert page["total"] == (len(ids) if total is None else total)
    assert page["pages"] == pages
    assert [row["id"] for row in page["jobs"]] == [str(i) for i in ids]


@pytest.mark.parametrize("field", ["path", "message"])
def test_literal_history_search(tmp_path, field):
    with estimate_guard():
        jobs = GuiJobService(core.default_config, db_path=tmp_path / "history.db")
        try:
            labels = ["Été", "E\u0301TE\u0301", "Ete", "Друзья", "Straße", "الكتاب", "a_b", "a%b",
                      "axb", "folder\\file", "a'b", 'a"b', "Night"]
            for index, label in enumerate(labels):
                path, message = (label + ".srt", "Done") if field == "path" else ("clip.srt", label)
                _add(jobs, index, path, message)
            for query, ids in (
                ("été", [1, 0]), ("e\u0301té", [1, 0]), ("ETE", [2]), ("дРуЗ", [3]),
                ("STRASSE", [4]), ("كتاب", [5]), ("_", [6]), ("%", [7]), ("a_b", [6]),
                ("a%b", [7]), ("\\", [9]), ("'", [10]), ('"', [11]), ("nIGHt", [12]),
                ("' OR 1=1 --", []), ("private-context", []), ("private-error", []), ("absent", []),
                ("", list(reversed(range(len(labels))))), ("   ", list(reversed(range(len(labels))))),
            ):
                _check(jobs.history_page(query=query), ids)
        finally:
            jobs.shutdown()


def test_reopened_jobs_api_filters_before_counting_and_paging(tmp_path, monkeypatch):
    database = tmp_path / "history.db"
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "profile")
    with estimate_guard():
        jobs = GuiJobService(core.default_config, db_path=database)
        try:
            _add(jobs, 1, "first/Été.srt", "Done")
            _add(jobs, 2, "second/Été.srt", "Done", provider="openrouter")
            _add(jobs, 3, "third/Été.srt", "Done", archived=True)
            _add(jobs, 4, "fourth/Été.srt", "Done")
            _add(jobs, 5, "fifth/clip.srt", "Été unavailable", state=JobState.FAILED)
            _add(jobs, 6, "sixth/clip.srt", "Done")
        finally:
            jobs.shutdown()
        app = create_app(config_loader=core.default_config, job_db_path=database)
        with TestClient(app, base_url="http://127.0.0.1") as client:
            client.get("/")

            def search(**options):
                response = client.get("/api/jobs", params={"q": "été", **options})
                assert response.status_code == 200
                return response.json()

            _check(search(page_size=2), [5, 4], total=4, pages=2)
            _check(search(page_size=2, page=2), [2, 1], total=4, pages=2)
            _check(search(q="first/été"), [1])
            _check(search(provider="free", state="completed"), [4, 1])
            _check(search(provider="openrouter"), [2])
            _check(search(state="failed"), [5])
            _check(search(archived=True), [3])
            _check(search(q=""), [6, 5, 4, 2, 1])


def test_missing_path_is_not_searchable_but_stored_message_is(tmp_path):
    jobs = GuiJobService(core.default_config, db_path=tmp_path / "history.db")
    try:
        for i, options in enumerate(({}, {"input_path": None})):
            _add(jobs, i, "stale.srt", "Друзья")
            jobs._db.execute("UPDATE gui_jobs SET spec_json=? WHERE id=?", (json.dumps(options), str(i)))
        _check(jobs.history_page(query="друзья"), [1, 0])
        for needle in ("stale", "null", "none"):
            _check(jobs.history_page(query=needle), [])
    finally:
        jobs.shutdown()


def test_repeated_search_near_history_limit_is_bounded():
    jobs = GuiJobService(core.default_config)
    try:
        for i in range(2000):
            _add(jobs, i, f"folder/{i}.srt", "Straße" if i % 2 == 0 else "Street")
        for needle in ("STRASSE", "straße", "strasse"):
            page = jobs.history_page(query=needle, page_size=5000)
            assert page["page_size"] == MAX_HISTORY_PAGE_SIZE == 100
            _check(page, range(1998, 1798, -2), total=1000, pages=10)
    finally:
        jobs.shutdown()
