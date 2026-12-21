"""Small native-dialog process. It prints one JSON object and exits."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from .native_picker import PICKER_KINDS


FILE_TYPES = {
    "spelling-dictionary": [("Hunspell dictionary", "*.aff"), ("All files", "*.*")],
    "subtitle": [("SubNyx subtitle inputs", "*.srt *.ass *.ssa *.vtt *.webvtt *.sup"), ("All files", "*.*")],
    "media": [("Media files", "*.mkv *.mp4 *.avi *.mov *.webm *.m4v *.ts *.m2ts"), ("All files", "*.*")],
    "context": [("Text files", "*.txt *.md"), ("All files", "*.*")],
    "glossary": [("JSON files", "*.json"), ("All files", "*.*")],
    "cast": [("Cast sheets", "*.json *.csv"), ("All files", "*.*")],
    "memory": [("SQLite databases", "*.sqlite *.sqlite3 *.db"), ("All files", "*.*")],
    "review-csv": [("SubNyx review CSV", "*.csv"), ("All files", "*.*")],
    "checkpoint": [("All files", "*.*")],
    "terminology": [("Terminology files", "*.csv *.json *.tmx"), ("All files", "*.*")],
    "settings-import": [("SubNyx settings", "*.json"), ("All files", "*.*")],
}


def pick(kind: str) -> str:
    if kind not in PICKER_KINDS:
        raise ValueError(f"unsupported picker kind: {kind}")
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        if kind in {"folder", "checkpoint", "run-directory", "output-directory"}:
            value = filedialog.askdirectory(title="Select a folder for SubNyx")
        elif kind in {
            "terminology-export", "diagnostic-export", "support-export",
            "settings-export", "preset-export",
        }:
            support_export = kind == "support-export"
            value = filedialog.asksaveasfilename(
                title=(
                    "Save SubNyx correction preset"
                    if kind == "preset-export"
                    else
                    "Export transferable SubNyx settings"
                    if kind == "settings-export"
                    else
                    "Export privacy-safe SubNyx support bundle"
                    if support_export
                    else "Export SubNyx project diagnostics"
                    if kind == "diagnostic-export"
                    else "Export SubNyx terminology"
                ),
                defaultextension=(
                    ".zip" if support_export
                    else ".json" if kind == "diagnostic-export"
                    else ".json" if kind in {"settings-export", "preset-export"}
                    else ".csv"
                ),
                filetypes=(
                    [("ZIP archive", "*.zip")]
                    if support_export
                    else [("JSON", "*.json")]
                    if kind in {"diagnostic-export", "settings-export", "preset-export"}
                    else [("CSV", "*.csv"), ("JSON", "*.json"), ("TMX", "*.tmx")]
                ),
            )
        else:
            value = filedialog.askopenfilename(
                title="Select a file for SubNyx",
                filetypes=FILE_TYPES.get(kind, [("All files", "*.*")]),
            )
        return str(Path(value).resolve()) if value else ""
    finally:
        root.destroy()


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        selected = pick(args[0] if args else "")
        print(json.dumps({"path": selected}, ensure_ascii=False))
        return 0
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
