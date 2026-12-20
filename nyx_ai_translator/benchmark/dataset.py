"""Benchmark item format, importers for the private evidence sets, split and verification.

Every item is one subtitle cue: English source, neighbouring source cues, the
speaker where known, the Nyx output that was actually delivered, and either an
accepted correction (``corrected``), a confirmed error without a reference
(``flagged``) or nothing because the output was judged good (``control``).
Each item records the evidence file and SHA-256 it came from.

Import is deterministic: the same evidence gives the same items, split and
hashes. Splits use the item ID hash, so adding a source never moves an item
between the development and held-out halves.
"""

from __future__ import annotations

import csv
import hashlib
import json
import random
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

SCHEMA = "nyx-benchmark-item/1"
IMPORTER_VERSION = "2026-12-04.1"
SEED = 20261204
LABELS = ("corrected", "flagged", "control")
FAILURE_TYPES = ("name", "addressee", "gender", "number", "role", "omission", "meaning", "grammar", "style",
                 "layout", "unknown", "none")
# Per-series caps keep the four sources comparable in size (seeded sample).
DEFAULT_CAP = 400


@dataclass(frozen=True)
class BenchmarkItem:
    item_id: str
    source_set: str
    episode: str
    cue: str
    source: str
    nyx_output: str
    label: str
    severity: str
    failure_type: str
    failure_type_basis: str
    neighbors_before: list[str] = field(default_factory=list)
    neighbors_after: list[str] = field(default_factory=list)
    speaker: str = ""
    reference: str | None = None
    reason: str = ""
    provenance: dict[str, str] = field(default_factory=dict)
    language_pair: tuple[str, str] = ("en", "ar")
    split: str = ""

    def as_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["language_pair"] = list(self.language_pair)
        return {"schema": SCHEMA, **data}

    @property
    def content_sha256(self) -> str:
        return _sha(json.dumps(self.as_dict(), ensure_ascii=False, sort_keys=True))


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def split_of(item_id: str) -> str:
    """Fixed half split by ID hash: never depends on what else was imported."""
    return "dev" if int(_sha("nyx-benchmark-split:" + item_id)[:8], 16) % 2 == 0 else "heldout"


def clean_text(text: str) -> str:
    """Comparable visible text: no ASS overrides, bidi marks or line-break placeholders."""
    text = (text or "").replace("\u200f", "").replace("\u200e", "").replace("\u061c", "")
    text = re.sub(r"\{[^}]*\}", "", text)
    text = re.sub(r"<ASS_BREAK_\d+>", " ", text).replace("\\N", " ").replace("\\n", " ")
    return " ".join(text.split())


_TYPE_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("name", ("name", "transliterat", "spelling of", "spelled")),
    ("addressee", ("addressee", "addressed", "address ", "listener", "vocative", "speaking to", "talking to")),
    ("gender", ("feminine", "masculine", "gender", "female", "male ")),
    ("number", ("dual", "plural", "singular", "number of", "grammatical number", "count")),
    ("role", ("subject", "object", "agent", "who ", "reversed", "role", "speaker", "perpetrator", "victim")),
    ("omission", ("omit", "omission", "missing", "drops", "dropped", "absent", "left out", "lost")),
    ("meaning", ("mean", "sense", "refer", "intended", "literal", "mistrans", "misread", "not the", "rather than")),
    ("grammar", ("grammar", "grammatical", "case", "agreement", "verb", "preposition", "construction", "typo",
                 "syntax", "tense", "negation")),
    ("style", ("natural", "idiomatic", "fluent", "stilted", "style", "collocation", "register", "smoother", "awkward",
               "concise", "polish", "wording")),
    ("layout", ("line break", "whitespace", "layout", "wrap", "break ")),
)


def failure_type_from_reason(reason: str) -> str:
    """Heuristic failure type from the recorded reason (marked as such in every item)."""
    text = " " + (reason or "").casefold() + " "
    for kind, words in _TYPE_RULES:
        if any(word in text for word in words):
            return kind
    return "unknown"


def _item(**kwargs: Any) -> BenchmarkItem:
    label = kwargs["label"]
    if label == "control":
        kwargs.setdefault("failure_type", "none")
        kwargs.setdefault("failure_type_basis", "none")
    else:
        kwargs.setdefault("failure_type", failure_type_from_reason(kwargs.get("reason", "")))
        kwargs.setdefault("failure_type_basis", "reason-keywords" if kwargs.get("reason") else "none")
    item = BenchmarkItem(**kwargs)
    return BenchmarkItem(**{**asdict(item), "language_pair": item.language_pair, "split": split_of(item.item_id)})


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8-sig"))


class _Provenance:
    """Hashes each evidence file once and returns its record for items."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.files: dict[str, str] = {}
        self._relative: dict[Path, str] = {}

    def __call__(self, path: Path, key: str) -> dict[str, str]:
        rel = self._relative.get(path)
        if rel is None:
            rel = self._relative[path] = path.resolve().relative_to(self.root).as_posix()
            self.files[rel] = file_sha256(path)
        return {"file": rel, "sha256": self.files[rel], "key": key}


# --------------------------------------------------------------------------- importers


def import_dexter(directory: Path, prov: _Provenance) -> list[BenchmarkItem]:
    """Dexter: Resurrection S02E01–05 (Phase 21 R0): accepted edits + blind-audited untouched cues."""
    edits_path, classes_path = directory / "edits-private.json", directory / "classification-private.json"
    blind_path, identity_path = directory / "blind.json", directory / "identity-private.json"
    classes = _read_json(classes_path)
    items = []
    for row in _read_json(edits_path):
        key = f'{row["episode"]}:{row["id"]}'
        category = classes.get(key, {}).get("category", "unclassified")
        before, after = (row.get("neighbors") or [None, None])[:2] if len(row.get("neighbors") or []) >= 2 else (None, None)
        items.append(_item(
            item_id=f"dexter:{key}", source_set="dexter-s02", episode=row["episode"], cue=str(row["id"]),
            source=row["source"], nyx_output=row["draft"].strip(), label="corrected", severity=category,
            neighbors_before=[before] if before else [], neighbors_after=[after] if after else [],
            reference=row["accepted"], reason=row.get("previous_reason") or classes.get(key, {}).get("reason", ""),
            provenance=prov(edits_path, key),
        ))
    identity = _read_json(identity_path)
    for row in _read_json(blind_path):
        episode, cue = identity[row["case"]]
        neighbors = row.get("neighbors") or []
        items.append(_item(
            item_id=f"dexter:{episode}:{cue}", source_set="dexter-s02", episode=episode, cue=str(cue),
            source=row["source"], nyx_output=row["draft"].strip(), label="control", severity="good",
            neighbors_before=neighbors[:1], neighbors_after=neighbors[1:2], provenance=prov(blind_path, row["case"]),
        ))
    return items


def _srt_cues(path: Path) -> list[tuple[str, str]]:
    rows = []
    for block in re.split(r"\n[ \t]*\n+", path.read_text(encoding="utf-8-sig").strip()):
        lines = block.splitlines()
        if len(lines) >= 3 and lines[0].strip().isdigit() and " --> " in lines[1]:
            rows.append((lines[0].strip(), "\n".join(lines[2:])))
    return rows


def import_odyssey(directory: Path, prov: _Provenance, rng: random.Random) -> list[BenchmarkItem]:
    """The Odyssey (2026): 227 final edits from the full review, and as many unchanged cues."""
    source_path, draft_path, decisions_path = directory / "source.srt", directory / "draft.srt", directory / "review-decisions.json"
    source = _srt_cues(source_path)
    draft = dict(_srt_cues(draft_path))
    order = [cue for cue, _ in source]
    text = dict(source)
    position = {cue: i for i, cue in enumerate(order)}

    def around(cue: str) -> tuple[list[str], list[str]]:
        i = position[cue]
        return [text[c] for c in order[max(0, i - 1):i]], [text[c] for c in order[i + 1:i + 2]]

    items, edited = [], set()
    for row in _read_json(decisions_path):
        cue = str(row["id"])
        edited.add(cue)
        before, after = around(cue)
        items.append(_item(
            item_id=f"odyssey:{cue}", source_set="odyssey", episode="film", cue=cue, source=text[cue],
            nyx_output=clean_text(row.get("before") or draft.get(cue, "")), label="corrected", severity="unclassified",
            neighbors_before=before, neighbors_after=after, reference=clean_text(row["text"]),
            reason=row.get("reason", ""), provenance=prov(decisions_path, cue),
        ))
    reviewed_path = directory / "reviewed.srt"
    reviewed = dict(_srt_cues(reviewed_path)) if reviewed_path.exists() else {}
    unchanged = [cue for cue in order if cue not in edited and cue in draft and clean_text(text[cue])
                 and (not reviewed or clean_text(reviewed.get(cue, "")) == clean_text(draft[cue]))]
    for cue in sorted(rng.sample(unchanged, min(len(edited), len(unchanged))), key=lambda c: position[c]):
        before, after = around(cue)
        items.append(_item(
            item_id=f"odyssey:{cue}", source_set="odyssey", episode="film", cue=cue, source=text[cue],
            nyx_output=clean_text(draft[cue]), label="control", severity="good",
            neighbors_before=before, neighbors_after=after, provenance=prov(draft_path, cue),
        ))
    return items


def import_dragon_ball(series: str, episodes: Iterable[Path], review_name: str, prov: _Provenance,
                       rng: random.Random, cap: int = DEFAULT_CAP) -> list[BenchmarkItem]:
    """Dragon Ball Kai/Super: final published text vs Nyx draft per cue.

    The draft is the translation job's ``review.csv``; the final is ``pairs.json``.
    A cue whose visible text changed is a correction (reason from the adjudication
    record when there is one); unchanged reviewed cues are controls.
    """
    corrected: list[BenchmarkItem] = []
    controls: list[BenchmarkItem] = []
    for episode_dir in episodes:
        csv_path, pairs_path, review_path = episode_dir / "review.csv", episode_dir / "pairs.json", episode_dir / review_name
        if not (csv_path.exists() and pairs_path.exists() and review_path.exists()):
            continue
        with csv_path.open(encoding="utf-8-sig", newline="") as handle:
            rows = {r["id"]: r for r in csv.DictReader(handle)}
        pairs = _read_json(pairs_path)
        review = _read_json(review_path)
        reasons = {str(a["id"]): a.get("reason", "") for a in review.get("applied", [])}
        order = [str(p["id"]) for p in pairs]
        english = {str(p["id"]): clean_text(p["en"]) for p in pairs}
        episode = episode_dir.name
        for i, pair in enumerate(pairs):
            cue = str(pair["id"])
            if cue not in rows or not english[cue]:
                continue
            draft, final = clean_text(rows[cue]["translated"]), clean_text(pair["ar"])
            if not draft or not final:
                continue
            common = dict(
                item_id=f"{series}:{episode}:{cue}", source_set=series, episode=episode, cue=cue,
                source=english[cue], nyx_output=draft,
                neighbors_before=[english[c] for c in order[max(0, i - 1):i]],
                neighbors_after=[english[c] for c in order[i + 1:i + 2]],
            )
            if draft != final:
                reason = reasons.get(cue) or "later manual or polish edit (no recorded reason)"
                corrected.append(_item(**common, label="corrected", severity="unclassified", reference=final,
                                       reason=reason, provenance=prov(pairs_path, cue)))
            else:
                controls.append(_item(**common, label="control", severity="good", provenance=prov(csv_path, cue)))
    corrected = rng.sample(corrected, min(cap, len(corrected)))
    controls = rng.sample(controls, min(len(corrected), len(controls)))
    return sorted(corrected + controls, key=lambda item: item.item_id)


def import_phase21(directory: Path, prov: _Provenance) -> list[BenchmarkItem]:
    """Phase 21 qualification (Frieren, Spy × Family): source-verified findings on delivered cues."""
    rescore_path, decision_path = directory / "rescore.json", directory / "final-decision.json"
    packets_path = directory / "all-packet-content.json"
    packets = _read_json(packets_path)

    def context(request_sha: str, cue: str) -> tuple[str, list[str], list[str]]:
        content = packets.get(request_sha) or ""
        try:
            payload = json.loads(content.rsplit("Translate all subtitle text:\n", 1)[1])
        except (IndexError, json.JSONDecodeError):
            return "", [], []
        ids = [str(p["id"]) for p in payload]
        if cue not in ids:
            return "", [], []
        i = ids.index(cue)
        return (str(payload[i].get("speaker") or ""), [payload[j]["text"] for j in range(max(0, i - 1), i)],
                [payload[j]["text"] for j in range(i + 1, min(len(ids), i + 2))])

    items = []
    findings = [(r, rescore_path) for r in _read_json(rescore_path)["ledger"]]
    findings += [(r, decision_path) for r in _read_json(decision_path)["new_material"]]
    for row, path in findings:
        cue = str(row["id"])
        speaker, before, after = context(row["request_sha256"], cue)
        severity = row["decision"]
        items.append(_item(
            item_id=f"phase21:{row['episode']}:{cue}", source_set="phase21-qual", episode=row["episode"], cue=cue,
            source=row.get("source") or row.get("en", ""),
            nyx_output=clean_text(row.get("export") or row.get("ar") or row.get("draft", "")),
            label="flagged" if severity == "material" else "control" if severity == "not-established" else "flagged",
            severity=severity, speaker=speaker, neighbors_before=before, neighbors_after=after,
            reason=row.get("reason", ""), provenance=prov(path, f"{row['episode']}:{cue}"),
        ))
    return items


# --------------------------------------------------------------------------- import / verify


# Source names the importer understands. Their folders are private and are given
# by the user (``--sources FILE`` / ``--source NAME=PATH``); none ship with Nyx.
SOURCE_NAMES = ("dexter", "phase21", "odyssey", "dbs", "dbk")


def build_items(evidence_root: Path, sources: dict[str, str], cap: int = DEFAULT_CAP) -> tuple[list[BenchmarkItem], dict[str, str]]:
    """Import every available source; return items and evidence file hashes."""
    prov = _Provenance(evidence_root.parent)
    items: list[BenchmarkItem] = []
    loaders: dict[str, Callable[[Path], list[BenchmarkItem]]] = {
        "dexter": lambda d: import_dexter(d, prov),
        "phase21": lambda d: import_phase21(d, prov),
        "odyssey": lambda d: import_odyssey(d, prov, random.Random(f"{SEED}:odyssey")),
        "dbs": lambda d: import_dragon_ball("dbs", sorted(p for p in d.iterdir() if p.is_dir()), "adjudication.json",
                                            prov, random.Random(f"{SEED}:dbs"), cap),
        "dbk": lambda d: import_dragon_ball("dbk", sorted(p for p in d.iterdir() if p.is_dir() and p.name.startswith("S")),
                                            "bilingual-review.json", prov, random.Random(f"{SEED}:dbk"), cap),
    }
    for name, relative in sources.items():
        directory = (evidence_root / relative).resolve()
        if directory.is_dir():
            items.extend(loaders[name](directory))
    ids = [item.item_id for item in items]
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates:
        raise ValueError(f"duplicate benchmark item IDs: {duplicates[:5]}")
    return sorted(items, key=lambda item: item.item_id), dict(sorted(prov.files.items()))


def _summary(items: list[BenchmarkItem]) -> dict[str, Any]:
    summary: dict[str, Any] = {}
    for item in items:
        bucket = summary.setdefault(item.source_set, {}).setdefault(item.split, {})
        bucket[item.label] = bucket.get(item.label, 0) + 1
    return summary


def _serialized(items: list[BenchmarkItem]) -> str:
    return "".join(json.dumps(item.as_dict(), ensure_ascii=False, sort_keys=True) + "\n" for item in items)


def _write_items(path: Path, items: list[BenchmarkItem]) -> str:
    text = _serialized(items)
    path.write_text(text, encoding="utf-8", newline="\n")
    return _sha(text)


def import_benchmark(evidence_root: Path, out: Path, sources: dict[str, str],
                     cap: int = DEFAULT_CAP) -> dict[str, Any]:
    """Write ``items.jsonl`` and ``manifest.json`` into ``out`` (a private folder)."""
    unknown = sorted(set(sources) - set(SOURCE_NAMES))
    if unknown or not sources:
        raise ValueError(f"benchmark sources must be some of {', '.join(SOURCE_NAMES)}; got {unknown or 'none'}")
    items, files = build_items(evidence_root, sources, cap)
    out.mkdir(parents=True, exist_ok=True)
    dataset_sha = _write_items(out / "items.jsonl", items)
    manifest = _manifest(evidence_root, sources, cap, items, files, dataset_sha)
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    return manifest


def _manifest(evidence_root: Path, sources: dict[str, str], cap: int, items: list[BenchmarkItem],
              files: dict[str, str], dataset_sha: str) -> dict[str, Any]:
    return {
        "schema": SCHEMA, "importer_version": IMPORTER_VERSION, "seed": SEED, "cap_per_series": cap,
        "evidence_root": str(evidence_root.resolve()), "sources": sources,
        "items": len(items), "items_sha256": dataset_sha,
        "split_sha256": {split: _sha("\n".join(i.item_id + ":" + i.content_sha256 for i in items if i.split == split))
                         for split in ("dev", "heldout")},
        "summary": _summary(items), "evidence_files": files,
        "failure_types": {kind: sum(i.failure_type == kind for i in items) for kind in FAILURE_TYPES},
        "note": "Private evidence. Never distribute. Failure types are keyword heuristics over recorded reasons.",
    }


def load_items(data: Path, split: str | None = None) -> list[BenchmarkItem]:
    items = []
    for line in (data / "items.jsonl").read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        row.pop("schema")
        row["language_pair"] = tuple(row["language_pair"])
        items.append(BenchmarkItem(**row))
    return [item for item in items if split in (None, "all", item.split)]


def verify_benchmark(data: Path) -> dict[str, Any]:
    """Re-import from the recorded evidence and compare every hash; nothing is written."""
    manifest = json.loads((data / "manifest.json").read_text(encoding="utf-8"))
    sources, cap = manifest["sources"], manifest["cap_per_series"]
    if (not isinstance(sources, dict) or not sources or set(sources) - set(SOURCE_NAMES)
            or not all(isinstance(v, str) and v for v in sources.values())
            or type(cap) is not int or cap < 0 or type(manifest["items"]) is not int
            or not isinstance(manifest["evidence_files"], dict)):
        return {"ok": False, "error": "Invalid benchmark manifest."}
    root = Path(manifest["evidence_root"])
    items, files = build_items(root, sources, cap)
    text = _serialized(items)
    identical = text.encode("utf-8") == (data / "items.jsonl").read_bytes()
    expected = _manifest(root, sources, cap, items, files, _sha(text))
    mismatches = [k for k in expected if k != "note" and expected[k] != manifest.get(k)]
    changed_files = sorted(k for k in set(files) | set(manifest["evidence_files"])
                           if files.get(k) != manifest["evidence_files"].get(k))
    traceable = all(item.provenance.get("file") in files and
                    item.provenance.get("sha256") == files[item.provenance["file"]] for item in items)
    return {
        "items_identical": identical, "manifest_mismatches": mismatches,
        "items_sha256": expected["items_sha256"],
        "recorded_items_sha256": (manifest["items_sha256"]
                                  if re.fullmatch("[a-f0-9]{64}", str(manifest.get("items_sha256"))) else None),
        "evidence_files_changed": changed_files, "traceable": traceable,
        "ok": identical and not mismatches and traceable,
    }
