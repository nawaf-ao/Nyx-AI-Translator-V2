import re
import subprocess
import sys
from pathlib import Path

from nyx_ai_translator import core


ROOT = Path(__file__).resolve().parents[1]


def test_documented_local_links_exist():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for relative in ("WINDOWS_QUICK_START.md", "examples/COMMANDS.md", "docs/MIGRATION_V0.3.1.md"):
        assert f"]({relative})" in readme
        assert (ROOT / relative).is_file()


def test_readme_wheel_examples_match_runtime_version():
    repository = "https://github.com/nawaf-ao/SubNyx-AI-Subtitle-Translator"
    for path in ("README.md", "docs/README.ar.md"):
        readme = (ROOT / path).read_text(encoding="utf-8")
        wheels = re.findall(r"nyx_ai_translator-[\w.-]+\.whl", readme)
        assert set(wheels) == {f"nyx_ai_translator-{core.VERSION}-py3-none-any.whl"}
        assert f"nyx_ai_translator-{core.VERSION}.tar.gz" in readme
        assert f"SubNyx-{core.VERSION}-Public-Source.zip" in readme
        assert f"]({repository}/releases/latest)" in readme
        assert "# SubNyx — AI Subtitle Translator" in readme
        assert "Translated by SubNyx" in readme
        assert "subnyx agent capabilities" in readme
        for prefix in ("subnyx", "nyx-translator"):
            for suffix in ("", "-gui", "-mcp"):
                assert f"`{prefix}{suffix}`" in readme


def test_migration_preserves_both_launcher_families_and_explains_rollback():
    guide = (ROOT / "docs/MIGRATION_V0.21.0.md").read_text(encoding="utf-8")
    commands = re.findall(r"`([^`\n]+\.cmd)`", guide)
    assert len(set(commands)) == 6
    for command in commands:
        assert (ROOT / command).is_file()
    for policy in ("nyx-only", "any-valid", "never-skip"):
        assert f"`{policy}`" in guide
    assert "0.20.4" in guide and "SRT" in guide and "overwrite off" in guide


def test_bilingual_readme_links_follow_the_renamed_headings():
    for folder, readme, reference in (
        (ROOT, "README.md", "docs/FEATURES.md"),
        (ROOT / "docs", "README.ar.md", "FEATURES.ar.md"),
    ):
        text = (folder / readme).read_text(encoding="utf-8")
        features = (folder / reference).read_text(encoding="utf-8")
        headings = re.findall(r"^#{2,4} (.*SubNyx.*)$", text, flags=re.MULTILINE)
        anchors = {re.sub(r"[^\w -]", "", h.lower()).replace(" ", "-") for h in headings}
        links = re.findall(r"\]\((?:[^()#]*\.md)?#([^()]*nyx[^()]*)\)", text + features)
        assert links and set(links) <= anchors


def test_documented_console_options_exist_in_cli():
    result = subprocess.run(
        [sys.executable, "-m", "nyx_ai_translator", "--help"], cwd=ROOT,
        capture_output=True, text=True, encoding="utf-8", errors="replace", check=True,
    )
    options = set(re.findall(r"--[a-z][a-z0-9-]*", result.stdout))
    examples = (ROOT / "examples" / "COMMANDS.md").read_text(encoding="utf-8")
    documented = set(re.findall(r"--[a-z][a-z0-9-]*", examples))
    assert documented <= options
