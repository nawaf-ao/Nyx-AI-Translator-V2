"""Job status errors must distinguish a missing record from a disconnected session."""
from fastapi.testclient import TestClient

from nyx_ai_translator import core
from nyx_ai_translator.gui.app import create_app


def test_job_status_codes_require_a_valid_session_and_keep_original_messages(tmp_path):
    app = create_app(config_loader=core.default_config, job_db_path=tmp_path / "jobs.db")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        denied = client.get("/api/jobs/absent")
        assert denied.status_code == 403
        assert denied.json() == {"error": "invalid GUI session", "code": "invalid-session"}
        client.get("/")
        missing = client.get("/api/jobs/absent")
        assert missing.status_code == 404
        assert missing.json() == {"error": "job not found", "code": "job-not-found"}
        assert client.get("/api/jobs").json()["total"] == 0
