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
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    wheels = re.findall(r"nyx_ai_translator-[\w.-]+\.whl", readme)
    assert set(wheels) == {f"nyx_ai_translator-{core.VERSION}-py3-none-any.whl"}


def test_documented_console_options_exist_in_cli():
    result = subprocess.run(
        [sys.executable, "-m", "nyx_ai_translator", "--help"], cwd=ROOT,
        capture_output=True, text=True, encoding="utf-8", errors="replace", check=True,
    )
    options = set(re.findall(r"--[a-z][a-z0-9-]*", result.stdout))
    examples = (ROOT / "examples" / "COMMANDS.md").read_text(encoding="utf-8")
    documented = set(re.findall(r"--[a-z][a-z0-9-]*", examples))
    assert documented <= options
