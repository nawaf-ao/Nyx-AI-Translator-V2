# Contributing

SubNyx welcomes focused bug fixes, tests, documentation corrections, provider
adapters, and subtitle-format improvements.

## Before opening a change

1. Use synthetic or freely redistributable subtitle fixtures. Do not commit
   movies, commercial subtitles, API keys, logs, databases, or support bundles.
2. Keep subtitle parsing, timing, styling, and rebuilding local. A provider
   should receive only the text and bounded context its capability declares.
3. Preserve UTF-8 output, cue IDs, timings, ASS fields/tags, and VTT structure.
4. Add tests for success, malformed responses, missing IDs, encoding, retries,
   and secret redaction when the change touches those areas.
5. Keep the Web GUI complete, the interactive terminal menu intentionally
   simple, and the machine CLI stable for automation.

## Development setup

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --constraint constraints/release.txt -e ".[test,gui,agent,ocr]" ruff mypy
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m ruff check .
.\.venv\Scripts\python.exe -m mypy nyx_ai_translator
```

On Linux/macOS, activate `.venv` and use `.venv/bin/python` instead.

## Check a local release candidate

Use a clean public staging tree outside the checkout. Run the following from a
Python 3.12 environment with the constrained build tools installed. Choose
fresh sibling directories for the stage, distributions and candidate.

~~~powershell
python scripts/build_publish_staging.py --destination ../nyx-stage
python -m build ../nyx-stage --outdir ../nyx-dist
python scripts/build_release_candidate.py --source-root ../nyx-stage --dist-dir ../nyx-dist --output-dir ../nyx-candidate
python scripts/verify_release_candidate.py --candidate ../nyx-candidate --source-root ../nyx-stage
python -m twine check ../nyx-candidate/nyx_ai_translator-*
~~~

The assembler copies the supplied wheel and sdist unchanged. Verification
checks their content against the public inventory, including staged metadata
when present. Without --source-root it checks internal consistency only.
The SBOM records release constraints. Record resolved dependencies separately
after installing the wheel into an empty environment and running pip check.
The unsigned assembly statement makes no claim about build execution or
reproducibility. These commands do not publish anything.
The verifier rejects new `MANIFEST.in` directives until reviewed. It currently supports `include` and `recursive-include`.

## Pull-request checklist

- Explain the user-visible behavior and compatibility impact.
- Include focused tests and run the complete suite.
- Run `python scripts/scan_release_secrets.py --source-root .`.
- Update README/docs, provider certification wording, and the changelog when
  behavior or requirements change.
- Never mark a provider or platform "tested" without real recorded evidence.

Security problems must follow [SECURITY.md](SECURITY.md), not a public issue.
