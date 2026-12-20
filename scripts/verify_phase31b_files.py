"""Guarded local qualification of publication, recovery and verified removal."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import platform
import shutil
import sys
import tempfile

import pytest

if __name__ == "__main__":
    sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "tests"), str(Path(__file__).resolve().parents[1])]

from scripts.verify_phase31_estimates import ROOT, VerificationError, check, fingerprint, source_directory
from phase31_support import estimate_guard
from nyx_ai_translator import core, data_lifecycle
from nyx_ai_translator.ocr import managed
from nyx_ai_translator.storage import publication


def _exercise(source, profile, before):
    cfg = core.default_config()
    text = source.read_bytes().decode("utf-8-sig")
    doc = core.parse_subtitle_text(text, ".srt")
    rendered = doc.serialize(core.rebuild_subtitle(doc, {u.id: u.original_text for u in doc.units}))
    expected = rendered.encode("utf-8-sig")
    home = source.parent
    occupied = home / "input.ar.srt"
    occupied.write_bytes(b"older")
    competitor = home / "input.ar.2.srt"

    def save():
        return core._publish_translation(source, source, "ar", ".srt", rendered, False, None, cfg)

    def race(event, candidate):
        if event == "before_publish" and candidate == competitor:
            with candidate.open("xb") as stream:
                stream.write(b"competitor")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(publication, "_hook", race)
        result = save()
    check(result.name == "input.ar.3.srt" and result.read_bytes() == expected, "complete publication")
    check(occupied.read_bytes() == b"older" and competitor.read_bytes() == b"competitor", "competition")
    check(all(fingerprint(result)[key] == before[key] for key in ("physical_sha256", "signature_sha256")),
          "physical cue structure")

    def fail(stage, path):
        raise PermissionError("injected")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(publication, "_publish_no_clobber", fail)
        try:
            save()
        except OSError as exc:
            check("recovery" in str(exc), "recovery guidance")
        else:
            raise VerificationError("expected publication failure")
    recovered = list(home.glob("*.recovery")) + list((profile / "recovery").glob("*.recovery"))
    check(len(recovered) == 1 and recovered[0].read_bytes() == expected, "recovery bytes")
    report = publication.json_artifact("report", home / "report.json", {"cues": before["cues"]})
    checkpoint = profile / "checkpoints/progress.json"
    checkpoint.parent.mkdir(parents=True, exist_ok=True)
    checkpoint.write_bytes(b"protected")
    manifest = profile / "runs/manifest.sqlite3"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_bytes(b"protected")
    protected = [source, result, checkpoint, report, manifest, *recovered]
    sentinels = {p: sha256(p.read_bytes()).digest() for p in protected}
    components = home / "components"
    cfg["ocr"]["components_dir"] = str(components)
    key = "a" * 64
    folder = managed.cache_folder(components, key)
    for ext in (".srt", ".json"):
        managed.publish(folder / (key + ext), b"synthetic")
    entry = next(row for row in data_lifecycle.inventory(profile, cfg)["entries"] if row["id"] == "ocr-cache")
    outcome = data_lifecycle.cleanup("ocr-cache", confirmed=True, revision=entry["revision"],
                                     config_root=profile, components_root=components, cfg=cfg)
    check(outcome["removed_files"] == 2 and outcome["status"] == "ok", "verified cleanup")
    check(all(sha256(p.read_bytes()).digest() == digest for p, digest in sentinels.items()), "protected material")
    return {"result": fingerprint(result), "recovery_sha256": sha256(expected).hexdigest(),
            "removed": outcome["removed_files"], "sentinels": len(protected), "occupied_names": 2}


def qualify(original: Path, parent: Path):
    original = original.resolve(strict=True)
    parent = parent.resolve()
    check(original.suffix.lower() == ".srt" and not parent.is_relative_to(original.parent), "input boundary")
    parent.mkdir(parents=True, exist_ok=True)
    listing = source_directory(original)
    before = fingerprint(original)
    check(before["cues"] > 0, "empty source")
    platform.system()
    with tempfile.TemporaryDirectory(dir=parent, prefix="nyx-files-") as tmp, pytest.MonkeyPatch.context() as patch:
        work = Path(tmp)
        profile = work / "profile"
        profile.mkdir()
        for name in ("APPDATA", "LOCALAPPDATA", "HOME", "USERPROFILE", "XDG_CONFIG_HOME",
                     "XDG_DATA_HOME", "TEMP", "TMP", "TMPDIR"):
            patch.setenv(name, str(profile))
        patch.setattr(tempfile, "tempdir", str(profile))
        patch.setenv("PYTHON_KEYRING_BACKEND", "keyring.backends.fail.Keyring")
        patch.setattr(core, "config_dir", lambda: profile)
        source = work / "input.en.srt"
        shutil.copyfile(original, source)
        check(fingerprint(source) == before, "source copy")
        try:
            with estimate_guard():
                result = _exercise(source, profile, before)
        finally:
            after = fingerprint(original)
            check(after == before and listing == source_directory(original), "source changed")
    return dict(result, before=before, after=after, original_inventory_unchanged=True,
                provider_denial="enforced by guard", cost=0)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--deny-provider-calls", action="store_true", required=True)
    args = parser.parse_args(argv)
    try:
        parent = ROOT / ".orchestrator/2026-12-15-phase31b/qualification/files"
        check(parent.resolve() == parent, "redirected run folder")
        result = qualify(args.input, parent)
        with tempfile.NamedTemporaryFile(dir=parent, suffix=".json", mode="w", encoding="utf8", delete=False) as file:
            json.dump(result, file, indent=2)
    except VerificationError as exc:
        print(f"Qualification failed at {exc}", file=sys.stderr)
        return 1
    except (Exception, SystemExit) as exc:
        print(f"Qualification failed ({type(exc).__name__})", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
