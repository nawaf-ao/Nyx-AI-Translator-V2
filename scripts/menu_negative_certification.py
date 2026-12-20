#!/usr/bin/env python3
"""Exercise interactive-menu validation, cancellation, and recovery paths."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "Media test" / "test-runs" / "v0.6.2-full-menu-certification-2026-07-15" / "fixtures"


def main() -> int:
    output = ROOT / "Media test" / "test-runs" / "v0.6.2-full-menu-certification-2026-07-15" / "negative-menu-paths"
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=output)
    parser.add_argument("--fixtures", type=Path, default=FIXTURES)
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    srt = args.fixtures / "tiny.en.srt"
    sup = args.fixtures / "tiny-pgs.en.sup"
    embedded = args.fixtures / "embedded-srt.mkv"
    no_subtitles = args.fixtures / "no-subtitles.mkv"
    missing = args.fixtures / "does-not-exist.srt"
    cases = {
        "missing-external-text": (["2", str(missing), "7"], "Subtitle file not found."),
        "wrong-external-text-type": (["2", str(sup), "7"], "Use menu option 3"),
        "missing-external-image": (["3", str(missing.with_suffix('.sup')), "7"], "Image subtitle file not found."),
        "wrong-external-image-type": (["3", str(srt), "7"], "accepts Blu-ray PGS .sup"),
        "cancel-external-ocr": (["3", str(sup), "n", "7"], "OCR translation cancelled."),
        "missing-video": (["1", str(missing.with_suffix('.mkv')), "7"], "Video file not found."),
        "video-without-subtitles": (["1", str(no_subtitles), "7"], "No embedded subtitle tracks found."),
        "invalid-embedded-track": (["1", str(embedded), "auto", "99", "7"], "Invalid subtitle track selection"),
        "missing-target-language": (["2", str(srt), "auto", "", "7"], "Target language is required."),
        "provider-back-cancels": (["2", str(srt), "auto", "ar", "5", "7"], "Translation cancelled."),
        "provider-submenu-back": (["2", str(srt), "auto", "ar", "1", "5", "5", "7"], "Translation cancelled."),
        "requirements-report": (["5", "7"], "embedded subtitle: available"),
    }
    results = []
    with tempfile.TemporaryDirectory(prefix="nyx-negative-menu-") as temporary:
        environment = os.environ.copy()
        environment["PYTHONUTF8"] = "1"
        environment["APPDATA"] = str(Path(temporary) / "appdata")
        # No negative path needs a real user credential or provider setting.
        for name, (answers, expected) in cases.items():
            completed = subprocess.run(
                [sys.executable, str(ROOT / "Nyx-AI-Translator.py")],
                input="\n".join(answers) + "\n", text=True, encoding="utf-8",
                capture_output=True, cwd=ROOT, env=environment, timeout=60, check=False,
            )
            log = completed.stdout + "\n--- STDERR ---\n" + completed.stderr
            (output / f"{name}.log").write_text(log, encoding="utf-8")
            passed = completed.returncode == 0 and expected.casefold() in log.casefold()
            results.append({"case": name, "passed": passed, "expected": expected, "returncode": completed.returncode})
            print(f"{name}: {'passed' if passed else 'FAILED'}")
    (output / "results.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    return 0 if all(result["passed"] for result in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
