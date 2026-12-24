"""Deterministic, provider-free cross-episode consistency audit."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import unicodedata
import warnings
from contextlib import closing
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterable, Mapping

from nyx_ai_translator.languages import normalize_language
from nyx_ai_translator.pipeline.glossary import global_terms, select_glossary, term_pattern, visible_term_text
from nyx_ai_translator.pipeline.quality import matching_terms, _normalize_glossary_term
from nyx_ai_translator.pipeline.scene_terms import bind_scene_terms
from nyx_ai_translator.subtitles.credits import aligned_units, source_for_alignment
from nyx_ai_translator.subtitles import checked_document, rebuild_subtitle
from nyx_ai_translator.subtitles.common import rendered_payloads
from nyx_ai_translator.reports.editing import validate_text_change
from nyx_ai_translator.storage import publication
from nyx_ai_translator.subtitle_encoding import read_subtitle_text

from .store import ProjectError, ProjectStore
from .terminology import TerminologyManager


_LATIN_WORD = re.compile(r"(?<![\w])[\w'’.-]{4,}(?![\w])", re.UNICODE)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _file_language(path: Path) -> str | None:
    from nyx_ai_translator.core import source_language_from_filename

    # Nyx may append a collision number or a reviewed-copy suffix after the language.
    stem = re.sub(r"(?:\.(?:\d+|(?:consistency-)?reviewed(?:-\d+)?))+$", "", path.stem)
    suffix = stem.rpartition(".")[2]
    if not re.fullmatch(r"[A-Za-z]+(?:[-_][A-Za-z0-9]{2,8})*", suffix):
        return None
    base = re.split("[-_]", suffix)[0]
    if len(base) == 2 or source_language_from_filename(Path(f"clip.{base}.srt")):
        return normalize_language(suffix)
    return None


def _contains(text: str, term: str) -> bool:
    normalized = _normalize_glossary_term(term)
    return bool(normalized and term_pattern(normalized).search(_normalize_glossary_term(text)))


@dataclass(frozen=True)
class ConsistencyFinding:
    id: str
    rule: str
    source_path: str
    output_path: str
    cue_id: str
    start: str
    end: str
    source_text: str
    target_text: str
    expected: str
    alternatives: tuple[str, ...]
    confidence: float
    status: str = "open"
    resolution: str = ""

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _interpretation(source, output) -> str:
    if source.interpretation or output.interpretation:
        return source.interpretation + "|" + output.interpretation
    return ""


def _pair_digest(source: Path, output: Path) -> str:
    return _digest(source) + _digest(output)


def _validate_payload(before: str, value: str) -> None:
    validate_text_change(before, value)
    if (any(unicodedata.category(ch) in {"Cc", "Zl", "Zp"} and ch != "\n" for ch in value)
            or any(not line.strip() or "-->" in line for line in value.split("\n"))):
        raise ProjectError("invalid control or subtitle boundary")
    # Include formatting characters in the ordered marker stream, alongside tags.
    def markers(text: str) -> list[str]:
        return re.findall(r"\{[^{}]*\}|<[^<>]*>|\\[Nnh]|\n|[\u00a0\u061c\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]", text)
    if markers(before) != markers(value):
        raise ProjectError("preserve presentation controls")


class ConsistencyAuditor:
    def __init__(self, store: ProjectStore) -> None:
        self.store = store
        self.terminology = TerminologyManager(store)
        self.notices: list[str] = []

    def _finding_id(
        self, evidence: str, rule: str, source_path: Path, output_path: Path, cue_id: str, expected: str
    ) -> str:
        value = "\0".join([
            str(self.store.path.resolve()), evidence, rule, str(source_path.resolve()), str(output_path.resolve()), cue_id, expected,
        ])
        return hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]

    @staticmethod
    def _documents(source_path: Path, output_path: Path):
        if not source_path.is_file() or not output_path.is_file():
            raise ProjectError("consistency audit paths must be existing subtitle files")
        source = checked_document(read_subtitle_text(source_path), source_path.suffix)
        output = checked_document(read_subtitle_text(output_path), output_path.suffix)
        source = source_for_alignment(source, output)
        targets = aligned_units(source, output)
        if len(source.units) != len(targets):
            raise ProjectError("source and output cue counts do not match")
        for left, right in zip(source.units, targets):
            if (
                (targets is output.units and left.id != right.id)
                or left.tags.get("__start__") != right.tags.get("__start__")
                or left.tags.get("__end__") != right.tags.get("__end__")
            ):
                raise ProjectError("source and output cue IDs/timing do not match")
        return source, targets, output

    def audit(
        self, pairs: Iterable[tuple[Path, Path]], *, replace_open: bool = True
    ) -> list[ConsistencyFinding]:
        self.notices.clear()
        defaults = self.store.load().defaults
        approved = [
            entry.as_dict() for entry in self.terminology.glossary_entries(status="approved")
            if entry.target_term
        ]
        findings: list[ConsistencyFinding] = []
        dismissed: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
        for row in self.findings("dismissed"):
            if row["rule"] == "unexpected-source-leftover":
                dismissed.setdefault((row["source_path"], row["output_path"], row["cue_id"]), []).append(row)
        for source_path, output_path in pairs:
            source_path = source_path.resolve()
            output_path = output_path.resolve()
            evidence = _pair_digest(source_path, output_path)
            source, targets, output = self._documents(source_path, output_path)
            if evidence != _pair_digest(source_path, output_path):
                raise ProjectError("subtitle changed during audit")
            evidence += _interpretation(source, output)
            src = _file_language(source_path) or defaults.source_language
            dst = _file_language(output_path)
            if not dst and len(defaults.target_languages) == 1:
                dst = defaults.target_languages[0]
            skipped: dict[str, int] = {}
            selected = select_glossary(approved, src or "auto", dst or "auto", skipped)
            if skipped and (not dst or src in ("", "auto")) and not self.notices:
                self.notices.append("Some glossary pairs could not be confirmed. Check file language suffixes and project defaults.")
            bind_scene_terms(source, None, source_path, dst or "auto", selected=selected, input_sha256=evidence[:64])
            terms = global_terms(selected)
            confidence = {row["target_term"]: row["confidence"] for row in selected}
            for source_unit, target_unit in zip(source.units, targets):
                source_text = source_unit.original_text
                target_text = target_unit.original_text
                start = str(source_unit.tags.get("__start__") or "")
                end = str(source_unit.tags.get("__end__") or "")
                matched = matching_terms(source_unit, terms)
                visible = visible_term_text(target_unit.text)
                # Match QA's rendering test. Arabic prefixes attach directly to the word.
                normalized = _normalize_glossary_term(visible)
                present = {value for value in matched.values() if _normalize_glossary_term(value) in normalized}
                for rendering in dict.fromkeys(matched.values()):
                    if rendering not in present:
                        findings.append(ConsistencyFinding(
                            id=self._finding_id(
                                evidence, "approved-term-violation", source_path, output_path,
                                target_unit.id, rendering,
                            ),
                            rule="approved-term-violation",
                            source_path=str(source_path),
                            output_path=str(output_path),
                            cue_id=target_unit.id,
                            start=start,
                            end=end,
                            source_text=source_text,
                            target_text=target_text,
                            expected=rendering,
                            alternatives=(target_text,),
                            confidence=max(0.70, confidence[rendering]),
                        ))
                source_words = {
                    word.rstrip(".") for word in _LATIN_WORD.findall(visible_term_text(source_unit.text))
                    if any(character.isalpha() for character in word)
                }
                leftovers = sorted(
                    word for word in source_words
                    if _contains(visible, word)
                    and not any(
                        _contains(term, word) and rendering in present
                        for term, rendering in matched.items()
                    )
                )
                if leftovers:
                    # A prior audit included punctuation and markup. Honour the dismissal
                    # only for these same files, cue and previously dismissed words.
                    prior = dismissed.get((str(source_path), str(output_path), target_unit.id), [])
                    if any(set(leftovers) <= {word.rstrip(".") for word in row["alternatives"]}
                           and row["id"] == self._finding_id(evidence, row["rule"], source_path, output_path,
                                                            target_unit.id, row["expected"]) for row in prior):
                        continue
                    expected = ", ".join(leftovers)
                    findings.append(ConsistencyFinding(
                        id=self._finding_id(
                            evidence, "unexpected-source-leftover", source_path, output_path,
                            target_unit.id, expected,
                        ),
                        rule="unexpected-source-leftover",
                        source_path=str(source_path),
                        output_path=str(output_path),
                        cue_id=target_unit.id,
                        start=start,
                        end=end,
                        source_text=source_text,
                        target_text=target_text,
                        expected=expected,
                        alternatives=tuple(leftovers),
                        confidence=0.75,
                    ))
        self._save(findings, replace_open=replace_open)
        return findings

    def _save(
        self, findings: Iterable[ConsistencyFinding], *, replace_open: bool
    ) -> None:
        timestamp = _now()
        with closing(sqlite3.connect(self.store.history_path)) as db:
            if replace_open:
                db.execute("DELETE FROM consistency_findings WHERE status='open'")
            for finding in findings:
                db.execute(
                    """INSERT INTO consistency_findings(
                        id,rule,source_path,output_path,cue_id,start,end,source_text,
                        target_text,expected,alternatives_json,confidence,status,
                        resolution,created_at,updated_at
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(id) DO UPDATE SET
                        source_text=excluded.source_text,target_text=excluded.target_text,
                        expected=excluded.expected,alternatives_json=excluded.alternatives_json,
                        confidence=excluded.confidence,updated_at=excluded.updated_at""",
                    (
                        finding.id, finding.rule, finding.source_path, finding.output_path,
                        finding.cue_id, finding.start, finding.end, finding.source_text,
                        finding.target_text, finding.expected,
                        json.dumps(finding.alternatives, ensure_ascii=False),
                        finding.confidence, finding.status, finding.resolution,
                        timestamp, timestamp,
                    ),
                )
            db.commit()

    def findings(self, status: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM consistency_findings"
        parameters: tuple[Any, ...] = ()
        if status:
            sql += " WHERE status=?"
            parameters = (status,)
        sql += " ORDER BY source_path,cue_id,rule"
        with closing(sqlite3.connect(self.store.history_path)) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute(sql, parameters).fetchall()
        return [
            {
                **dict(row),
                "alternatives": json.loads(row["alternatives_json"]),
            }
            for row in rows
        ]

    def resolve(self, finding_id: str, action: str, value: str = "") -> dict[str, Any]:
        allowed = {
            "dismiss": "dismissed",
            "approve-variant": "resolved",
            "canonical": "resolved",
            "corrected": "resolved",
            "reopen": "open",
        }
        if action not in allowed:
            raise ProjectError("invalid consistency resolution")
        resolution = json.dumps({"action": action, "value": value}, ensure_ascii=False)
        with closing(sqlite3.connect(self.store.history_path)) as db:
            cursor = db.execute(
                """UPDATE consistency_findings
                SET status=?,resolution=?,updated_at=? WHERE id=?""",
                (allowed[action], resolution, _now(), finding_id),
            )
            if cursor.rowcount != 1:
                raise ProjectError("consistency finding not found")
            db.commit()
        return next(row for row in self.findings() if row["id"] == finding_id)

    def apply_corrections(
        self, output_path: Path, corrections: Mapping[str, str], *,
        finding_ids: list[str] | None = None, notices: list[str] | None = None,
    ) -> Path:
        if not isinstance(corrections, Mapping) or not corrections or any(
            not isinstance(k, str) or not isinstance(v, str) or not v.strip()
            for k, v in corrections.items()
        ):
            raise ProjectError("supply nonempty text for each corrected cue")
        if finding_ids is not None and (
            not isinstance(finding_ids, list) or not finding_ids
            or any(not isinstance(key, str) for key in finding_ids)
            or len(set(finding_ids)) != len(finding_ids)
        ):
            raise ProjectError("select the open findings to correct")
        output_path = output_path.resolve(strict=True)
        digests = {output_path: _digest(output_path)}
        document = checked_document(read_subtitle_text(output_path), output_path.suffix)
        units = {unit.id: unit for unit in document.units}
        for cue_id, value in corrections.items():
            if cue_id not in units:
                raise ProjectError("correction contains an unknown cue id")
            unit = units[cue_id]
            _validate_payload(unit.original_text, value)

        def recheck() -> None:
            if any(_digest(path) != digest for path, digest in digests.items()):
                raise ProjectError("subtitle changed since audit")

        def candidates() -> Iterable[Path]:
            for index in range(1, 10001):
                number = "" if index == 1 else f"-{index}"
                yield output_path.with_name(f"{output_path.stem}.consistency-reviewed{number}{output_path.suffix}")

        with closing(sqlite3.connect(self.store.history_path)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            revisions = {output_path: _interpretation(document, document)}
            covered: set[str] = set()
            for key in finding_ids or []:
                row = db.execute("SELECT * FROM consistency_findings WHERE id=? AND status='open'", (key,)).fetchone()
                if not row or row["cue_id"] not in corrections or Path(row["output_path"]) != output_path:
                    raise ProjectError("select matching open findings from this project")
                source = Path(row["source_path"])
                if source not in digests:
                    digests[source] = _digest(source)
                    revisions[source] = _interpretation(checked_document(read_subtitle_text(source), source.suffix), document)
                evidence = digests[source] + digests[output_path] + revisions[source]
                expected = self._finding_id(evidence, row["rule"], source,
                                            output_path, row["cue_id"], row["expected"])
                if key != expected or units[row["cue_id"]].original_text != row["target_text"]:
                    raise ProjectError("stale finding, repeat the audit")
                covered.add(row["cue_id"])
            if finding_ids and covered != set(corrections):
                raise ProjectError("each correction requires a matching finding")
            corrected, _ = publication.reviewed(
                document, rebuild_subtitle(document, corrections, raw=True), candidates(),
                protected=tuple(digests), recheck=recheck, numbered=True,
                expected=rendered_payloads(document, corrections, raw=True),
            )
            if finding_ids:
                try:
                    self._resolve_copy(db, finding_ids, corrected)
                except sqlite3.Error:
                    # Closing the uncommitted connection rolls back the entire group.
                    message = f"Corrected copy saved at {corrected}. Check and resolve the open findings manually."
                    if notices is None:
                        warnings.warn(message, stacklevel=2)
                    else:
                        notices.append(message)
            return corrected

    @staticmethod
    def _resolve_copy(db: sqlite3.Connection, finding_ids: list[str], corrected: Path) -> None:
        resolution = json.dumps({"action": "corrected", "value": str(corrected)}, ensure_ascii=False)
        cursor = db.executemany(
            "UPDATE consistency_findings SET status='resolved',resolution=?,updated_at=? WHERE id=? AND status='open'",
            [(resolution, _now(), key) for key in finding_ids],
        )
        if cursor.rowcount != len(finding_ids):
            raise sqlite3.IntegrityError("finding changed")
        db.commit()
