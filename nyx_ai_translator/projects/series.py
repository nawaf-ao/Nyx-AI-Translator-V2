"""Series memory (Phase 24 Gate 4): one show's cast sheet, approved glossary and translation memory,
kept on this computer and reused by every episode of that show. Nothing is sent anywhere by this module.

Folder: ``<Nyx config folder>/series/<slug>/`` with ``series.json``, ``cast.json``, ``glossary.json`` and
``memory.sqlite`` (translation memory: entries are only reused after the user approves them).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from nyx_ai_translator.storage import publication

from .cast import load_cast_file, merge_sheets, normalize_sheet, sheet_to_csv
from .store import ProjectError


def series_root(root: Path | None = None) -> Path:
    if root is not None:
        return Path(root)
    from nyx_ai_translator import core
    return core.config_dir() / "series"


def slug(show_name: str) -> str:
    name = " ".join(str(show_name or "").split())
    if not name or len(name) > 120:
        raise ProjectError("Series memory needs a show/media name of at most 120 characters.")
    readable = re.sub(r"[^a-z0-9]+", "-", name.casefold()).strip("-")[:40] or "series"
    return f"{readable}-{hashlib.sha256(name.casefold().encode('utf-8')).hexdigest()[:8]}"


def series_dir(show_name: str, root: Path | None = None) -> Path:
    return series_root(root) / slug(show_name)


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def _read_json(path: Path, default: Any) -> Any:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def _pair(source: str, target: str) -> str:
    from nyx_ai_translator.languages import normalize_language
    langs = [normalize_language(v).lower() for v in (source, target)]
    if not all(re.fullmatch(r"[a-z]{2,3}(?:-[a-z0-9]{2,8})*", v) for v in langs):
        return ""
    return "--".join(langs)


def load_series(show_name: str, root: Path | None = None, *, source: str = "", target: str = "") -> dict[str, Any]:
    folder = series_dir(show_name, root)
    pair = _pair(source, target)
    glossary = _read_json(folder / "glossaries" / (pair + ".json"), {}) if pair else {}
    if not isinstance(glossary, dict):
        raise ProjectError(f"Series glossary is not a JSON object: {folder / 'glossary.json'}")
    return {
        "show_name": " ".join(show_name.split()),
        "folder": str(folder),
        "cast": normalize_sheet(_read_json(folder / "cast.json", {"version": 1, "cast": []}))[0],
        "glossary": {str(k).strip(): str(v).strip() for k, v in glossary.items() if str(k).strip() and str(v).strip()},
        "memory_path": str(folder / "memory.sqlite"),
    }


def _touch(show_name: str, folder: Path) -> None:
    if not (folder / "series.json").exists():
        _write_json(folder / "series.json", {"version": 1, "show_name": " ".join(show_name.split())})


def save_cast(show_name: str, sheet: dict[str, Any], root: Path | None = None) -> dict[str, Any]:
    """Merge ``sheet`` into the series cast (the newer entry wins for the same name) and save it."""
    folder = series_dir(show_name, root)
    _touch(show_name, folder)
    merged = merge_sheets(load_series(show_name, root)["cast"], sheet)
    _write_json(folder / "cast.json", merged)
    return merged


def save_glossary(show_name: str, terms: dict[str, str], root: Path | None = None, *,
                  source: str, target: str) -> dict[str, str]:
    pair = _pair(source, target)
    if not pair:
        raise ProjectError("A series glossary requires an explicit source and target language.")
    folder = series_dir(show_name, root)
    _touch(show_name, folder)
    merged = {**load_series(show_name, root, source=source, target=target)["glossary"], **terms}
    _write_json(folder / "glossaries" / (pair + ".json"), dict(sorted(merged.items())))
    return merged


def list_series(root: Path | None = None) -> list[dict[str, Any]]:
    base = series_root(root)
    rows = []
    for meta in sorted(base.glob("*/series.json")) if base.exists() else []:
        name = _read_json(meta, {}).get("show_name", "")
        if name:
            info = load_series(name, root)
            pairs = list((meta.parent / "glossaries").glob("*.json"))
            rows.append({"show_name": name, "cast": len(info["cast"]["cast"]),
                         "glossary_terms": sum(len(_read_json(p, {})) for p in pairs),
                         "glossary_pairs": sorted(p.stem for p in pairs),
                         "unassigned_glossary": (meta.parent / "glossary.json").exists(),
                         "has_memory": Path(info["memory_path"]).exists()})
    return rows


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="nyx-translator series",
                                     description="Show, import or export one series' memory (JSON output).")
    parser.add_argument("--show", help="Show/media name (as used with --show-name); omit to list series")
    parser.add_argument("--import-cast", type=Path, help="Cast JSON or CSV to merge into the series cast")
    parser.add_argument("--export-cast", type=Path, help="Write the series cast to this .json or .csv file")
    parser.add_argument("--import-glossary", type=Path, help="Glossary JSON object to merge into the series glossary")
    parser.add_argument("--source-language", default="")
    parser.add_argument("--target-language", default="")
    parser.add_argument("--assign-legacy", action="store_true", help="Copy the old unassigned glossary to this pair")
    parser.add_argument("--preview", action="store_true", help="Preview term assignment without writing")
    parser.add_argument("--export-glossary", type=Path, help="Export the selected language pair")
    args = parser.parse_args(argv)
    try:
        exports: list[Path] = []
        for destination in (args.export_cast, args.export_glossary):
            if destination:
                publication.explicit(destination, exports)
                exports.append(destination)
        if args.import_glossary or args.assign_legacy or args.export_glossary:
            if not args.show or not _pair(args.source_language, args.target_language):
                raise ProjectError("Choose --show, --source-language and --target-language.")
        if not args.show:
            print(json.dumps({"series": list_series()}, ensure_ascii=False))
            return 0
        if args.import_cast and not args.preview:
            save_cast(args.show, load_cast_file(args.import_cast))
        pair_args = dict(source=args.source_language, target=args.target_language)
        if args.import_glossary or args.assign_legacy:
            from nyx_ai_translator.pipeline.context import load_glossary
            original = args.import_glossary or series_dir(args.show) / "glossary.json"
            terms = load_glossary(original, source_language=args.source_language, target_language=args.target_language)
            current = load_series(args.show, **pair_args)["glossary"]
            if args.assign_legacy:
                terms = {**terms, **current}  # migration never replaces pair-specific approvals
            if args.preview:
                print(json.dumps({"pair": pair_args, "before": len(current), "after": len({**current, **terms})}))
                return 0
            save_glossary(args.show, terms, **pair_args)
        info = load_series(args.show, **pair_args)
        if args.export_glossary:
            publication.json_artifact("series-glossary", args.export_glossary, info["glossary"], generated=False)
        if args.export_cast:
            text = (sheet_to_csv(info["cast"]) if args.export_cast.suffix.lower() == ".csv"
                    else json.dumps(info["cast"], ensure_ascii=False, indent=1) + "\n")
            publication.publish(text.encode("utf-8"), [args.export_cast])
        print(json.dumps({"show_name": info["show_name"], "cast": info["cast"]["cast"],
                          "glossary_terms": len(info["glossary"]),
                          "translation_memory": Path(info["memory_path"]).exists()}, ensure_ascii=False))
        return 0
    except (ValueError, OSError) as exc:
        print(json.dumps({"error": str(exc)}))
        return 1
