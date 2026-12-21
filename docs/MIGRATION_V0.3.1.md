# Migration to the v0.3.1 package

> See [the SubNyx migration guide](MIGRATION_V0.21.0.md) for the 0.21.0 rename.

> Historical instructions for version 0.3.1. Current releases have optional OCR support. For today's installation steps and requirements, see the [installation guide](../README.md#install).

Nyx-AI-Translator is installable from the project directory:

```bash
python -m pip install .
```

The preferred command is now `nyx-translator`. Existing automation does not
need an immediate rewrite: `python Nyx-AI-Translator.py` and
`python -m nyx_ai_translator` use the same CLI, configuration, checkpoints,
provider aliases, output naming, and report schemas.

## Entry-point mapping

| Existing command | Installed equivalent |
|---|---|
| `python Nyx-AI-Translator.py --check` | `nyx-translator --check` |
| `python Nyx-AI-Translator.py --subtitle FILE ...` | `nyx-translator --subtitle FILE ...` |
| `python Nyx-AI-Translator.py --video FILE ...` | `nyx-translator --video FILE ...` |
| `python Nyx-AI-Translator.py --folder DIR ...` | `nyx-translator --folder DIR ...` |

User configuration remains under the existing Nyx configuration directory.
API-key environment variables and `config.json` fields are unchanged. Existing
`.nyx-progress` checkpoints remain compatible when the input hash, languages,
and requested provider match.

The package intentionally does not include tests, media samples, `.hermes`
research, generated run evidence, or user configuration/secrets.

OCR is not part of the normal dependency set. Image subtitle tracks continue
to return a clear `needs-ocr` status and guidance; OCR remains deferred.
