"""Public wording changes must leave automation and existing data recognizable."""

from contextlib import closing
import json
from pathlib import Path

import pytest

from nyx_ai_translator import cli, core
from nyx_ai_translator.providers.evidence import PROVIDER_ROUTES
from nyx_ai_translator.reports.artifacts import write_batch_reports
from nyx_ai_translator.reports.manifest import BatchManifest
from nyx_ai_translator.reports.review_server import REVIEW_HTML


@pytest.mark.parametrize("command", [
    "", "project-cast", "series", "season-terms", "cast-draft", "benchmark", "bilingual-review",
])
def test_human_help_uses_public_command(command, capsys):
    with pytest.raises(SystemExit) as result:
        cli.main([*command.split(), "--help"])
    assert result.value.code == 0
    output = capsys.readouterr().out
    assert f"subnyx {command}".strip() in output.splitlines()[0]
    assert "nyx-translator" not in output
    if not command:
        assert core.DISPLAY_NAME in output
        assert "nyx-only" in output and "SubNyx" in output


def test_setup_and_invalid_arguments_use_public_command(monkeypatch, capsys):
    monkeypatch.setattr(core, "print_requirement_report", lambda: None)
    monkeypatch.setattr(core, "system_dependency_help", lambda **kw: "dependency command")
    core.install_requirements_prompt()
    setup = capsys.readouterr().out
    assert "subnyx --install-deps --yes" in setup
    assert "SubNyx.py --install-deps --yes" in setup
    with pytest.raises(SystemExit) as failure:
        cli.main(["--unknown-argument"])
    assert failure.value.code == 2
    assert "subnyx" in capsys.readouterr().err


def test_review_and_batch_reports_keep_recorded_run_identity(tmp_path):
    assert "<title>SubNyx Review</title>" in REVIEW_HTML
    with closing(BatchManifest(tmp_path)) as manifest:
        run_id = manifest.start_run({})
        files = write_batch_reports(manifest, run_id)
    report = files["html"].read_text(encoding="utf8")
    assert f"<title>SubNyx run {run_id}</title>" in report
    assert f"<h1>SubNyx run {run_id}</h1>" in report
    assert json.loads(files["json"].read_text(encoding="utf8"))["run"]["id"] == run_id


def test_agent_skill_keeps_technical_identifiers_and_provider_status():
    directory = Path(__file__).resolve().parents[1] / "agent-skills" / "nyx-translate-subtitles"
    skill = (directory / "SKILL.md").read_text(encoding="utf8")
    metadata = (directory / "agents" / "openai.yaml").read_text(encoding="utf8")
    assert core.DISPLAY_NAME in metadata and "$nyx-translate-subtitles" in metadata
    assert "subnyx agent inspect" in skill and "subnyx-mcp" in skill
    assert "nyx_inspect_input" in skill and "NYX_AGENT_ALLOWED_ROOTS" in skill
    route = next(r for r in PROVIDER_ROUTES if r.slug == "ai-google-cloud")
    assert route.certification == "not-tested"
    assert "Not tested by SubNyx" in route.certification_note
