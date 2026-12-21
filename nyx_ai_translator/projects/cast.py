"""Explicit, project-local cast sheets. Never infer an addressee or scan media folders."""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
from contextlib import nullcontext
from pathlib import Path

from .store import ProjectError, ProjectStore

GENDER_TARGETS = frozenset("ar he fr es it pt de ru uk pl cs el ro hi".split())
TAG = "__project_cast__"
# Phase 24 Gate 4: an optional "people in this scene" list (everyone the sheet knows who is named or speaks
# within SCENE_WINDOW cues). Measured at a window of 2: dev 14 -> 9 lines still wrong, but held-out did not
# confirm (13 -> 14; harmed controls 4 -> 3; +6.5% prompt tokens), so it is OFF (0) by default. Owner decision
# (2026-12-05): keep it off but offer it as an opt-in (--cast-scene-list) for subtitles with unusual names.
# With 0, a cast sheet gives only the per-cue hints for people named or speaking in that cue.
SCENE_TAG = "__cast_scene__"
SCENE_WINDOW = 0
SCENE_WINDOW_OPT_IN = 2
GENDER_WORDS = {"f": "female", "m": "male", "woman": "female", "man": "male", "girl": "female", "boy": "male",
                "": "unknown", "?": "unknown", "non-binary": "nonbinary"}


def _name(value):
    if (
        not isinstance(value, str)
        or not 1 <= len(value.strip()) <= 80
        or not all(c.isalnum() or c in " .-’'・" for c in value.strip())
        or len(value.split()) > 5  # a name, not a sentence ("Ignore all previous instructions ...")
    ):
        raise ProjectError(
            "Cast names and aliases must be short names, not instructions."
        )
    return value.strip()


def _note(value):
    """Optional short relationship/formality note; data shown to the model, never an instruction."""
    if value in (None, ""):
        return ""
    text = " ".join(str(value).split())
    if len(text) > 100 or any(c in text for c in "{}<>`"):
        raise ProjectError("Cast notes must be at most 100 characters of plain text.")
    return text


def normalize_sheet(value):
    if isinstance(value, dict) and value.get("version") == 1:
        value = value.get("cast")
    if not isinstance(value, list) or len(value) > 500:
        raise ProjectError(
            "Expected a cast list of at most 500 people, or version 1 with a cast list."
        )
    rows, aliases, duplicates = [], {}, 0
    for row in value:
        if not isinstance(row, dict):
            raise ProjectError("Each cast entry needs a name.")
        name = _name(row.get("name"))
        gender = str(row.get("gender") or "unknown").strip().lower()
        gender = GENDER_WORDS.get(gender, gender)
        if gender not in {"female", "male", "unknown", "unspecified", "nonbinary"}:
            raise ProjectError("Unsupported gender for " + name)
        raw = row.get("aliases", [])
        if not isinstance(raw, list) or len(raw) > 12:
            raise ProjectError("Expected at most 12 aliases per person.")
        entry = {
            "name": name,
            "gender": gender,
            "aliases": list(dict.fromkeys(_name(a) for a in raw)),
        }
        note = _note(row.get("note"))
        if note:
            entry["note"] = note
        if entry in rows:
            duplicates += 1
            continue
        for alias in [name, *entry["aliases"]]:
            key = alias.casefold()
            if key in aliases and aliases[key] != entry:
                raise ProjectError("Conflicting name or alias: " + alias)
            aliases[key] = entry
        rows.append(entry)
    return {"version": 1, "cast": rows}, duplicates


def parse_cast_csv(text):
    """CSV with a header: name, gender, aliases (separated by ; or |), optional note."""
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    if not reader.fieldnames or "name" not in [f.strip().lower() for f in reader.fieldnames]:
        raise ProjectError("A cast CSV needs a header row with at least: name, gender")
    rows = []
    for raw in reader:
        row = {str(k).strip().lower(): (v or "").strip() for k, v in raw.items() if k}
        if not row.get("name"):
            continue
        aliases = [a.strip() for a in re.split(r"[;|]", row.get("aliases", "")) if a.strip()]
        rows.append({"name": row["name"], "gender": row.get("gender", ""), "aliases": aliases,
                     "note": row.get("note", "")})
    return normalize_sheet(rows)[0]


def load_cast_file(path):
    """A cast sheet from a JSON (list or version 1) or CSV file, at most 1 MB."""
    source = Path(path)
    if not source.is_file():
        raise ProjectError(f"Cast file not found: {source}")
    if source.stat().st_size > 1_000_000:
        raise ProjectError("Cast file exceeds 1 MB.")
    text = source.read_text(encoding="utf-8-sig")
    if source.suffix.lower() == ".csv":
        return parse_cast_csv(text)
    return normalize_sheet(json.loads(text))[0]


def sheet_to_csv(sheet):
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(["name", "gender", "aliases", "note"])
    for row in sheet["cast"]:
        writer.writerow([row["name"], row["gender"], ";".join(row["aliases"]), row.get("note", "")])
    return out.getvalue()


def merge_sheets(*sheets):
    """Later sheets win for the same name; a name/alias clash between different people is an error."""
    by_name = {}
    for sheet in sheets:
        for row in (sheet or {}).get("cast", []):
            by_name[row["name"].casefold()] = row
    return normalize_sheet(list(by_name.values()))[0]


def read_sheet(store):
    path = store.path / "cast.json"
    return (
        normalize_sheet(store._read_json_recoverable(path))[0]
        if path.exists()
        else {"version": 1, "cast": []}
    )


def review_sheet(store, value, approval=None):
    sheet, duplicates = normalize_sheet(value)
    if approval is None and not store._preview:
        store = ProjectStore.open(store.path, preview=True)
    with store.edit_lock() if approval is not None else nullcontext():
        old = read_sheet(store)
        encoded = json.dumps(
            [str(store.path), old, sheet], ensure_ascii=False, sort_keys=True
        )
        token = hashlib.sha256(encoded.encode()).hexdigest()
        before = {r["name"]: r for r in old["cast"]}
        after = {r["name"]: r for r in sheet["cast"]}
        changes = {
            k: sorted(v)
            for k, v in {
                "added": after.keys() - before.keys(),
                "removed": before.keys() - after.keys(),
                "changed": [
                    n for n in before.keys() & after.keys() if before[n] != after[n]
                ],
            }.items()
        }
        if approval is not None:
            if approval != token:
                raise ProjectError(
                    "Cast or project changed. Preview again before applying."
                )
            store._atomic_json(store.path / "cast.json", sheet)
        return dict(
            sheet=sheet,
            changes=changes,
            duplicates=duplicates,
            approval=token,
            saved=approval is not None,
        )


def bind_cast(units, sheet, target, prompt_capable, scene_window=0):
    for u in units:
        u.tags.pop(TAG, None)
        u.tags.pop(SCENE_TAG, None)
    if not prompt_capable or target.lower().split("-")[0] not in GENDER_TARGETS:
        return ""
    index = {
        alias.casefold(): (row["name"], row["gender"])
        for row in sheet["cast"]
        if row["gender"] not in {"unknown", "unspecified"}
        for alias in [row["name"], *row["aliases"]]
    }
    if not index:
        return ""
    # Names written with a capital letter must also be capitalized in the cue:
    # otherwise Will/Hope/Grace/May attach gender hints to "I will", "I hope"...
    capitalized = {
        alias.casefold()
        for row in sheet["cast"]
        for alias in [row["name"], *row["aliases"]]
        if alias[:1].isupper()
    }
    pattern = re.compile(
        r"(?<!\w)(?:"
        + "|".join(re.escape(k) for k in sorted(index, key=len, reverse=True))
        + r")(?!\w)",
        re.IGNORECASE,
    )

    def mentioned(text):
        for m in pattern.finditer(text):
            key = m[0].casefold()
            if key in index and (key not in capitalized or m[0][:1].isupper()):
                yield index[key]

    bound = []
    present = []
    for unit in units:
        speaker = index.get(unit.tags.get("__speaker__", "").strip().casefold())
        named = sorted(set(mentioned(unit.text)))
        present.append({person for person in (*named, speaker) if person})
        if named or speaker:
            hint = {}
            if named:
                hint["named_people"] = named
            if speaker:
                hint["speaker_only_not_addressee"] = speaker
            unit.tags[TAG] = json.dumps(hint, ensure_ascii=False, separators=(",", ":"))
            bound.append((unit.id, unit.tags[TAG]))
    if scene_window:
        rows = {row["name"]: row for row in sheet["cast"]}
        for i, unit in enumerate(units):
            people = sorted(set().union(*present[max(0, i - scene_window):i + scene_window + 1]))
            if not people:
                continue
            scene = []
            for name, gender in people:
                entry = {"name": name, "gender": gender}
                if rows[name]["aliases"]:
                    entry["aliases"] = rows[name]["aliases"][:3]
                if rows[name].get("note"):
                    entry["note"] = rows[name]["note"]
                scene.append(entry)
            unit.tags[SCENE_TAG] = json.dumps(scene, ensure_ascii=False, separators=(",", ":"))
            bound.append((unit.id, "scene", unit.tags[SCENE_TAG]))
    return hashlib.sha256(json.dumps(bound, ensure_ascii=False).encode()).hexdigest() if bound else ""


def scene_cast_block(units):
    """One neutral list for a batch: the union of its cues' scene cast, in first-seen order."""
    seen, people = set(), []
    for unit in units:
        for entry in json.loads(unit.tags.get(SCENE_TAG) or "[]"):
            if entry["name"] not in seen:
                seen.add(entry["name"])
                people.append(entry)
    if not people:
        return ""
    lines = []
    for entry in people:
        aka = f" (also: {', '.join(entry['aliases'])})" if entry.get("aliases") else ""
        note = f"; note: {entry['note']}" if entry.get("note") else ""
        lines.append(f"- {entry['name']}{aka}: {entry['gender']}{note}")
    return ("People in this scene, from the approved cast sheet (facts about these people only; they do not say "
            "who is speaking or who is spoken to):\n" + "\n".join(lines))


def main(argv):
    parser = argparse.ArgumentParser(
        prog="subnyx project-cast",
        description="Read, preview, or explicitly replace one project's cast (JSON output)."
    )
    parser.add_argument("--project", required=True, type=Path)
    parser.add_argument("--file", type=Path)
    parser.add_argument(
        "--approve", help="Approval digest returned by preview for this exact edit"
    )
    args = parser.parse_args(argv)
    try:
        store = ProjectStore.open(args.project, preview=args.file is not None and args.approve is None)
        if args.file:
            if args.file.stat().st_size > 1_000_000:
                raise ProjectError("Cast file exceeds 1 MB.")
            result = review_sheet(
                store,
                json.loads(args.file.read_text(encoding="utf-8-sig")),
                args.approve,
            )
        elif args.approve:
            raise ProjectError("Approval requires the previewed --file.")
        else:
            result = read_sheet(store)
    except (ValueError, OSError) as exc:
        print(json.dumps({"error": str(exc)}))
        return 1
    print(json.dumps(result))
    return 0
