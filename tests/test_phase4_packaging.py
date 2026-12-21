import tomllib
from pathlib import Path

from nyx_ai_translator import core


ROOT = Path(__file__).resolve().parents[1]


def test_pyproject_declares_package_and_console_entry_point():
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project = data["project"]
    assert project["name"] == "nyx-ai-translator"
    assert project["version"] == core.VERSION
    assert project["requires-python"] == ">=3.11"
    for command in ("subnyx", "nyx-translator"):
        assert project["scripts"][command] == "nyx_ai_translator.cli:main"
        assert project["scripts"][command + "-gui"] == "nyx_ai_translator.gui.launcher:main"
        assert project["scripts"][command + "-mcp"] == "nyx_ai_translator.agent.mcp_server:main"
    assert not any(dependency.startswith("deep-translator") for dependency in project["dependencies"])
    assert not any(dependency.startswith("requests") for dependency in project["dependencies"])
    assert "certifi>=2026.10.18" in project["dependencies"]
    assert "lingua-language-detector>=1.4.2,<2; python_version < '3.12'" in project["dependencies"]
    assert "lingua-language-detector>=2.2,<3; python_version >= '3.12'" in project["dependencies"]


def test_distribution_excludes_private_and_generated_trees():
    find = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["setuptools"]["packages"]["find"]
    assert find["include"] == ["nyx_ai_translator*"]
    assert "tests*" in find["exclude"]
    assert "Media test*" in find["exclude"]


def test_source_distribution_includes_subtitle_test_fixtures():
    manifest = (ROOT / "MANIFEST.in").read_text(encoding="utf-8")
    assert "include THIRD_PARTY_NOTICES.md" in manifest
    assert "include WINDOWS_QUICK_START.md" in manifest
    assert "recursive-include nyx_ai_translator/agent/schemas *.json" in manifest
    assert "recursive-include docs *.md" in manifest
    assert "recursive-include agent-skills/nyx-translate-subtitles" in manifest
    assert "recursive-include packaging/docker" in manifest
    assert "recursive-include tests/fixtures" in manifest
    for extension in ("*.json", "*.srt", "*.ass", "*.ssa", "*.vtt"):
        assert extension in manifest


def test_distribution_packages_agent_schemas():
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert data["tool"]["setuptools"]["package-data"]["nyx_ai_translator.agent"] == [
        "schemas/*.json"
    ]
    assert "mcp>=1.30,<2" in data["project"]["optional-dependencies"]["agent"]
    data_files = data["tool"]["setuptools"]["data-files"]
    assert data_files["share/doc/nyx-ai-translator"] == [
        "THIRD_PARTY_NOTICES.md",
        "docs/AGENT_INTEGRATION.md",
        "docs/DIAGNOSTICS_AND_SUPPORT.md",
    ]
    assert "agent-skills/nyx-translate-subtitles/SKILL.md" in data_files[
        "share/nyx-ai-translator/agent-skills/nyx-translate-subtitles"
    ]
