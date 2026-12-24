"""Localhost-only editable subtitle review service."""

from __future__ import annotations

import csv
import hashlib
import json
import secrets
import threading
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from nyx_ai_translator.models import TranslationUnit
from nyx_ai_translator.reports.review_glossary import ReviewGlossary, STALE
from nyx_ai_translator.storage import publication
from nyx_ai_translator.pipeline.memory import TranslationMemory
from nyx_ai_translator.pipeline.readability import cue_reading, review_limits
from nyx_ai_translator.subtitles import checked_document, rebuild_subtitle, strip_bidi_presentation_controls
from nyx_ai_translator.subtitle_encoding import read_subtitle_text
from nyx_ai_translator.subtitles.common import rendered_payloads
from nyx_ai_translator.subtitles.credits import aligned_units, source_for_alignment
from nyx_ai_translator.reports.review_layout import raw_correction
from nyx_ai_translator.reports.editing import validate_payload
from nyx_ai_translator.reports.editing import apply_preview, edit_fingerprint, preview_replacement, preview_preset


class ReviewSession:
    def __init__(self, source_path: Path, output_path: Path, review_csv: Path | None = None, memory_path: Path | None = None, *, input_encoding: str = "auto") -> None:
        self.source_path = source_path.resolve()
        self.output_path = output_path.resolve()
        self._input_hashes = self._fingerprints()
        self.input_encoding = input_encoding
        source_doc = checked_document(read_subtitle_text(source_path, override=input_encoding), source_path.suffix)
        self.output_doc = checked_document(read_subtitle_text(output_path), output_path.suffix)
        self.source_doc = source_for_alignment(source_doc, self.output_doc)
        self.interpretation = (self.source_doc.interpretation, self.output_doc.interpretation)
        self.output_doc.output_ext = output_path.suffix.lower()
        if self._fingerprints() != self._input_hashes:
            raise ValueError("subtitle changed while opening review; reopen the matching files")
        targets = aligned_units(self.source_doc, self.output_doc)
        if len(self.source_doc.units) != len(targets):
            raise ValueError(
                "source and translated subtitles have different cue counts; "
                "choose the matching files before review"
            )
        self._aligned = dict(zip((u.id for u in self.source_doc.units),targets))
        for source, translated in zip(self.source_doc.units, targets):
            source_timing = (source.tags.get("__start__"), source.tags.get("__end__"))
            output_timing = (translated.tags.get("__start__"), translated.tags.get("__end__"))
            if source_timing != output_timing or (
                len(targets)==len(self.output_doc.units) and source.id!=translated.id
            ):
                raise ValueError(
                    "source and translated subtitle cue IDs/timings do not match; "
                    "choose the matching files before review"
                )
        self.review_csv = review_csv
        self.memory_path = memory_path
        self.reading_settings: dict[str, Any] | None = None
        # Timing and profile are fixed at open. Retain only the last measurement per cue.
        self._readings: dict[str, tuple[str, dict[str, Any]]] = {}
        self.rows = self._rows()
        self._edit_lock = threading.RLock()
        self._preview: dict[str, Any] | None = None
        self._undo: list[dict[str, Any]] = []
        self._terms = ReviewGlossary(self.source_path, self.output_path, self.source_doc.units, self._aligned)
        self.glossary = self._terms.rows

    @property
    def glossary_path(self) -> Path | None:
        return self._terms.path

    def _fingerprints(self) -> tuple[str, str]:
        return (hashlib.sha256(self.source_path.read_bytes()).hexdigest(),
                hashlib.sha256(self.output_path.read_bytes()).hexdigest())

    def _target_language(self) -> str:
        """Target language from the output name (``x.ar.ass``), else from its script."""
        from nyx_ai_translator.languages import normalize_language
        for part in reversed(self.output_path.name.split(".")[1:-1]):
            if part.casefold().startswith(("reviewed", "failed", "partial")) or part.isdigit():
                continue
            code = normalize_language(part)
            if code and code != "auto" and len(code.split("-")[0]) in {2, 3}:
                return code
            break
        text = " ".join(u.text for u in self.output_doc.units)
        arabic = sum("؀" <= ch <= "ۿ" for ch in text)
        latin = sum(ch.isascii() and ch.isalpha() for ch in text)
        return "ar" if arabic > latin else "auto"

    def _matches_csv(self, row: dict[str, str], source: TranslationUnit, draft: str, language: str) -> bool:
        """Check the identity fields supplied by the report. Older CSVs may omit them."""
        from nyx_ai_translator.pipeline.qa import arabic_script_punctuation, strip_rtl_ass_inline_emphasis
        from nyx_ai_translator.subtitles.integrity import _timestamp_seconds
        from nyx_ai_translator.subtitles.vtt import escape_visible

        if ("original" in row or any(self.interpretation)) and row.get("original") != source.original_text:
            return False
        for key in ("start", "end"):
            saved, current = row.get(key), source.tags.get(f"__{key}__", "")
            if saved and saved != current:
                before, now = _timestamp_seconds(saved), _timestamp_seconds(current)
                if before is None or before != now:
                    return False

        # write_review_csv restores tags before the final player-facing transformations.
        text = row.get("translated", draft)
        if text == draft:
            return True
        if not text:
            return False
        payload = strip_bidi_presentation_controls(draft)
        if text == payload:
            return True
        # A Latin-heavy draft without a language suffix can still have Nyx's
        # RTL presentation. Accept only an exact match after rendering.
        if language == "auto" and draft != payload:
            language = "ar"
        rendered = arabic_script_punctuation(text, language)
        if self.output_doc.format == "vtt":
            rendered = escape_visible(rendered, raw=True)
        if "__leading__" in source.tags and rendered != payload:
            rendered = strip_rtl_ass_inline_emphasis(rendered, language, "emphasis")
        return rendered == payload

    def _rows(self) -> list[dict[str, str]]:
        # Phase 23 F9: every row gets Nyx's own per-cue check, so a cue is never
        # shown as "ok" just because no review CSV sits beside the output.
        from nyx_ai_translator.models import ValidationResult
        from nyx_ai_translator.pipeline.qa import inline_spacing_issue, suspicious_inline_spacing, unit_review_severity
        by_id: dict[str, dict[str, str]] = {}
        if self.review_csv and self.review_csv.exists():
            with self.review_csv.open(encoding="utf-8-sig", newline="") as handle:
                by_id = {row["id"]: row for row in csv.DictReader(handle)}
        if by_id and any(self.interpretation):
            self.source_doc.parse_warnings.append(
                "The subtitle reading changed. Unmatched earlier review rows are omitted. "
                "Saving a new review CSV at the same path replaces those rows."
            )
        from nyx_ai_translator.pipeline.dismissed import issue_note, load_dismissed, warning_key
        target_language = self._target_language()
        dismissed = load_dismissed()
        rank = {"ok": 0, "warning": 1, "error": 2}
        rows = []
        for source in self.source_doc.units:
            translated = self._aligned[source.id]
            existing = by_id.get(source.id, {})
            if existing and not self._matches_csv(existing, source, translated.original_text, target_language):
                existing = {}
            # Check the words in Nyx's placeholder form (markup already removed).
            # Marker preservation was enforced when the job ran, so it is skipped here.
            words_only = replace(source, tags={k: v for k, v in source.tags.items() if k.startswith("__")})
            live_severity, live_warnings = unit_review_severity(
                words_only, translated.text, ValidationResult(ok=True, errors=[], warnings=[]),
                target_language,
            )
            saved_severity = existing.get("severity") or "ok"
            severity = max(saved_severity, live_severity, key=lambda value: rank.get(value, 1))
            notes = [n for n in str(existing.get("warnings") or "").split("; ") if n]
            saved_notes = set(notes)
            notes += [n for n in live_warnings.split("; ") if n and n not in notes]
            spacing_note = None
            if suspicious_inline_spacing(source.original_text, translated.original_text, target_language):
                issue = inline_spacing_issue(source.id)
                spacing_note = issue_note(issue.origin, issue.code, issue.message)
                if spacing_note not in notes:
                    notes.append(spacing_note)
            kept = [n for n in notes if warning_key(target_language, source.original_text, translated.original_text, n) not in dismissed]
            if spacing_note and spacing_note in kept and severity == "ok":
                severity = "warning"
            elif (spacing_note and spacing_note in saved_notes and saved_severity == "warning"
                  and live_severity == "ok" and all(n.startswith((
                      "source ", "translation unbalanced-target-lines: ", "profile minimum is ",
                      "translation inconsistent-repeated-source: ", "translation suspicious-identical-target: ",
                      "translation possible-name: ",
                  )) for n in kept)):
                # The CSV stores a single severity. The spacing warning was dismissed,
                # leaving only known informational notes. Keep unknown warnings intact.
                severity = "ok"
            if notes and not kept:
                severity = "ok"  # Phase 24 Gate 9: every warning on this line was dismissed by the user
            notes = kept
            rows.append({
                "id": source.id, "original": source.original_text,
                "translated": translated.original_text,
                "severity": severity,
                "warnings": "; ".join(notes),
                "start": source.tags.get("__start__", ""),
                "end": source.tags.get("__end__", ""),
            })
        return rows

    def gui_readings(self, edits: dict[str, str]) -> dict[str, Any]:
        from nyx_ai_translator.pipeline.dismissed import load_dismissed, warning_key
        from nyx_ai_translator.pipeline.qa import _timestamp_seconds

        language = self._target_language()
        profile, style = review_limits(language, self.reading_settings or {})
        dismissed = load_dismissed()
        readings = {}
        for source in self.source_doc.units:
            unit = self._aligned[source.id]
            text = edits.get(source.id, unit.original_text)
            cached = self._readings.get(source.id)
            if cached is None or cached[0] != text:
                start, end = (_timestamp_seconds(unit.tags.get(key, "")) for key in ("__start__", "__end__"))
                duration = end - start if start is not None and end is not None else 0
                result = cue_reading(text, self.output_doc.format, duration, profile, unit=unit, arabic_style=style)
                self._readings[source.id] = (text, result)
            else:
                result = cached[1]
            # Dismissals can change independently of the text.
            if dismissed and result["issues"]:
                result = dict(result, issues=[issue for issue in result["issues"] if warning_key(
                    language, source.original_text, text, "reading:" + issue) not in dismissed])
            readings[source.id] = result
        return readings

    def gui_data(self) -> dict[str, Any]:
        data = self.data()
        readings = self.gui_readings({})
        data["rows"] = [dict(row, reading=readings[row["id"]], speaker=source.tags.get("__speaker__", ""))
                        for row, source in zip(data["rows"], self.source_doc.units)]
        return data

    def dismiss_warnings(self, cue_id: str) -> dict[str, Any]:
        """Dismiss the warnings shown on one line; they stay dismissed when the same line is translated again."""
        from nyx_ai_translator.pipeline.dismissed import dismiss, warning_key
        row = next((r for r in self.rows if r["id"] == cue_id), None)
        if row is None:
            raise ValueError("unknown cue ID")
        source = next(u for u in self.source_doc.units if u.id == cue_id)
        language = self._target_language()
        notes = row["warnings"].split("; ")
        if self.reading_settings is not None:
            notes.extend("reading:" + issue for issue in self.gui_readings({})[cue_id]["issues"])
        dismiss(warning_key(language, source.original_text, row["translated"], note) for note in notes if note)
        self.rows = self._rows()
        return self.gui_data() if self.reading_settings is not None else self.data()

    def data(self) -> dict[str, Any]:
        tm_entries = []
        if self.memory_path and self.memory_path.exists():
            with TranslationMemory(self.memory_path) as tm:
                tm_entries = [entry.__dict__ for entry in tm.entries()]
        with self._edit_lock:
            return {"warnings": self.source_doc.parse_warnings + self.output_doc.parse_warnings,
                    "source": str(self.source_path), "output": str(self.output_path), "rows": self.rows,
                    "translation_memory": tm_entries, **self._terms.data()}

    def save_request(self, payload: Any) -> Path:
        if not isinstance(payload, dict) or set(payload) != {"edits"}:
            raise ValueError("expected a review request containing edits")
        return self.save(payload["edits"])

    def save(self, edits: dict[str, str]) -> Path:
        if not isinstance(edits, dict):
            raise ValueError("review edits must be an object keyed by cue ID")
        if self._fingerprints() != self._input_hashes:
            raise ValueError("source or draft changed since review opened; reopen before saving")
        if set(edits) - self._aligned.keys():
            raise ValueError("unknown cue ID in review edits")
        mapping = {}
        for key, value in edits.items():
            u = self._aligned[key]
            if value != u.original_text:
                value = validate_payload(u.original_text, value, ass=self.output_doc.format == "ass")
                mapping[u.id] = raw_correction(u, value, self.output_doc.format)
        rendered = rebuild_subtitle(self.output_doc, mapping, raw=True)

        def recheck() -> None:
            if self._fingerprints() != self._input_hashes:
                raise ValueError("source or draft changed since review opened; reopen before saving")

        reviewed, _ = publication.reviewed(
            self.output_doc, rendered, publication.review_names(self.output_path),
            protected=(self.source_path, self.output_path), recheck=recheck, numbered=True,
            expected=rendered_payloads(self.output_doc, mapping, raw=True),
        )
        return reviewed

    def edit_action(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Client drafts stay local; preview/apply/undo never writes a subtitle."""
        with self._edit_lock:
            edits = payload.get("edits")
            known = set(self._aligned)
            if not isinstance(edits, dict) or set(edits) != known or not all(isinstance(v, str) for v in edits.values()):
                raise ValueError("supply the complete current cue mapping")
            action = payload.get("action")
            if action == "preview":
                self._preview = (preview_preset(edits, payload["preset"], payload.get("cue_ids")) if "preset" in payload else
                    preview_replacement(edits, payload.get("find"), payload.get("replacement"),
                        payload.get("cue_ids"), whole_word=payload.get("whole_word") is True))
                self._preview["preview_id"] = secrets.token_urlsafe(18)
                return dict(self._preview)
            if action == "apply":
                if self._preview is None or payload.get("preview_id") != self._preview["preview_id"]:
                    raise ValueError("preview expired; preview again")
                updated = apply_preview(edits, self._preview)
                if self._preview["changes"]:
                    self._preview["after_fingerprint"] = edit_fingerprint(updated)
                    self._undo.append(self._preview)
                    del self._undo[:-20]
                self._preview = None
            elif action == "undo":
                if not self._undo:
                    raise ValueError("no bulk correction to undo")
                updated = apply_preview(edits, self._undo[-1], undo=True)
                self._undo.pop()
                self._preview = None
            else:
                raise ValueError("unknown review edit action")
            return {"edits": updated, "can_undo": bool(self._undo), "saved": False}

    def memory_suggestions(self, cue_id: str, source_language: str, target_language: str) -> list[dict[str, object]]:
        if not self.memory_path or not self.memory_path.is_file():
            raise ValueError("attach an existing translation memory first")
        unit = next((unit for unit in self.source_doc.units if unit.id == cue_id), None)
        if unit is None:
            raise ValueError("unknown cue ID")
        with TranslationMemory(self.memory_path, read_only=True) as memory:
            return memory.suggest(unit.original_text, source_language, target_language)

    def optimize_memory_search(self) -> dict[str, object]:
        if not self.memory_path or not self.memory_path.is_file():
            raise ValueError("attach an existing translation memory first")
        with TranslationMemory(self.memory_path) as memory:
            return memory.build_search_index()

    def language_aid(self, payload: dict[str, Any]) -> dict[str, Any]:
        from nyx_ai_translator.reports.language_aids import approved_terms, run_spelling, terminology_matches, word_spans
        terms = list(self.glossary)
        if payload.get("glossary_path"):
            path = Path(str(payload["glossary_path"]))
            if not path.is_file() or path.suffix.lower() != ".json" or path.stat().st_size > 1024 * 1024:
                raise ValueError("choose an approved glossary JSON file of at most 1 MB")
            loaded = json.loads(path.read_text(encoding="utf-8-sig"))
            terms.extend(loaded.get("entries", []) if isinstance(loaded, dict) else loaded)
        approved = approved_terms(terms)
        language = str(payload.get("language", ""))
        if payload.get("action") == "terms":
            unit = next((u for u in self.source_doc.units if u.id == payload.get("cue_id")), None)
            if unit is None or len(unit.original_text) > 8000:
                raise ValueError("choose an existing source cue of at most 8000 characters")
            return {"matches": terminology_matches(unit.original_text, language, approved), "approved_terms": len(approved), "saved": False}
        if payload.get("action") != "spelling":
            raise ValueError("unknown language aid")
        edits = payload.get("edits")
        known = set(self._aligned)
        if not isinstance(edits, dict) or set(edits) - known:
            raise ValueError("unknown cue in spelling request")
        ignore_text = payload.get("ignore_text", "")
        if not isinstance(ignore_text, str) or len(ignore_text) > 10000:
            raise ValueError("exclusions must be text of at most 10000 characters")
        exclusions = [word for word, _, _ in word_spans(ignore_text)]
        exclusions.extend(word for term in approved for word, _, _ in word_spans(term["target_term"]))
        result = run_spelling({"edits": edits, "language": language,
            "dictionary_path": payload.get("dictionary_path", ""),
            "confirm_dictionary_language": payload.get("confirm_dictionary_language") is True,
            "ignore_words": exclusions})
        return {**result, "saved": False, "checked_cues": len(edits)}

    def set_tm_status(self, entry_id: int, status: str) -> None:
        if not self.memory_path:
            raise ValueError("translation memory is not configured")
        with TranslationMemory(self.memory_path) as tm:
            tm.set_status(entry_id, status)

    def set_glossary_status(self, source_term: str, status: str, **decision: str) -> None:
        self.glossary_action(dict(source_term=source_term, status=status, **decision))

    def glossary_action(self, payload: Any) -> None:
        def check_inputs() -> None:
            if self._fingerprints() != self._input_hashes:
                raise ValueError(STALE)

        with self._edit_lock:
            try:
                self._terms.action(payload, check_inputs)
            except OSError as exc:
                raise ValueError("Could not save the glossary. Check the file and reopen review.") from exc
            self.glossary = self._terms.rows


REVIEW_HTML = r"""<!doctype html><html><head><meta charset="utf-8"><title>SubNyx Review</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>body{font-family:system-ui;background:#0f1219;color:#edf2fa;margin:clamp(8px,3vw,24px)}button,input{padding:8px;margin:4px}table{width:100%;border-collapse:collapse}th,td{border:1px solid #394357;padding:8px;vertical-align:top}textarea{width:100%;min-height:64px;background:#171d28;color:#fff}.warning{background:#3a2d13}.error{background:#481f25}.panel{background:#171d28;padding:12px;margin:12px 0;border-radius:8px}
.panel{overflow-wrap:anywhere}input{box-sizing:border-box;max-width:95%}
#glossary article{border-top:1px solid #394357;padding:12px 0}
#glossary article p{margin:.5em 0}#glossary bdi{white-space:pre-line}
#glossary small{color:#b2c6df}#approvalStatus{position:sticky;top:0;background:#171d28;padding:8px}
</style></head>
<body><h1>SubNyx subtitle review</h1><div class="panel"><button onclick="filter('all')">All</button><button onclick="filter('warning')">Warnings</button><button onclick="filter('error')">Errors</button><input id="search" placeholder="Search" oninput="filter(current)"><button id="save" onclick="save()">Save reviewed copy</button><span id="status"></span></div>
<div style="overflow:auto"><table><thead><tr><th>ID / time</th><th>Source</th><th>Editable translation</th><th>QA</th></tr></thead><tbody id="cues"></tbody></table></div>
<div class="panel" id="approvals"><p role="status" id="approvalStatus"></p><h2>Translation memory approvals</h2><div id="tm"></div><h2>Glossary approvals</h2>
<p>Check each suggestion against the saved cues. Approve or reject it in this job’s file, or leave it undecided. Saving changes no subtitles and starts no jobs.</p>
<p>To reuse approved terms, choose this file for a future translation. Rerunning with different terms can invalidate saved progress and incur charges.</p>
<div id="glossary"></div></div>
<script>let data,current='all',saved={};const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
async function load(){data=await (await fetch('/api/data')).json();document.getElementById('cues').innerHTML=data.rows.map(r=>`<tr class="cue ${esc(r.severity)}" data-severity="${esc(r.severity)}"><td>${esc(r.id)}<br>${esc(r.start)} ${esc(r.end)}</td><td dir="auto" translate="no">${esc(r.original)}</td><td><textarea dir="auto" data-id="${esc(r.id)}">${esc(r.translated)}</textarea></td><td>${esc(r.warnings)}</td></tr>`).join('');saved=values();renderApprovals();}
function filter(s){current=s;let q=document.getElementById('search').value.toLowerCase();document.querySelectorAll('.cue').forEach(r=>r.style.display=(s==='all'||r.dataset.severity===s)&&r.innerText.toLowerCase().includes(q)?'table-row':'none');}
function values(){return Object.fromEntries([...document.querySelectorAll('textarea[data-id]')].map(t=>[t.dataset.id,t.value]));}
function glossaryDirty(){return [...document.querySelectorAll('#glossary input')].some(i=>i.value!==i.defaultValue);}
window.addEventListener('beforeunload',e=>{
  if(glossaryDirty()||Object.entries(values()).some(([id,text])=>saved[id]!==text)){e.preventDefault();e.returnValue='';}
});
async function save(){
  const snapshot=values(), edits={}, button=document.getElementById('save'), status=document.getElementById('status');
  for(const row of data.rows) if(snapshot[row.id]!==row.translated) edits[row.id]=snapshot[row.id];
  button.disabled=true;
  try {
    const r=await fetch('/api/save',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({edits})});
    const j=await r.json();
    if(r.ok && j.path) saved=snapshot;
    status.textContent=j.path||j.error;
  } catch {status.textContent='Save failed. Your edits are still here.';}
  finally {button.disabled=false;}
}
async function action(url,payload){
  const note=document.getElementById('approvalStatus'), controls=document.querySelectorAll('#approvals button,#approvals input');
  const drafts=new Map();
  for(const article of document.querySelectorAll('[data-row-id]')){
    if(article.dataset.rowId!==payload.row_id)drafts.set(article.dataset.rowId,Array.from(article.querySelectorAll('input'),i=>i.value));
  }
  controls.forEach(e=>e.disabled=true);
  note.textContent='Checking…';
  try {
    const response=await fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
    const result=await response.json();
    if(!response.ok||!result.ok){
      note.textContent=result.error||'Could not save this decision.';
      controls.forEach(e=>e.disabled=false);
      return;
    }
    const refreshed=await fetch('/api/data');
    if(!refreshed.ok)throw new Error();
    const latest=await refreshed.json();
    if(url==='/api/glossary' && (latest.glossary_revision===payload.revision ||
        latest.glossary_file!==(payload.select_file||data.glossary_file) ||
        (payload.row_id&&!latest.glossary.some(row=>row.row_id===payload.row_id&&row.status===payload.status&&
          (payload.status!=='approved'||row.target_term===payload.target_term.trim())))))throw new Error();
    data=latest;
    renderApprovals();
    for(const article of document.querySelectorAll('[data-row-id]')){
      const values=drafts.get(article.dataset.rowId);
      if(values)article.querySelectorAll('input').forEach((input,index)=>input.value=values[index]);
      if(article.dataset.rowId===payload.row_id)article.querySelector('[name=term]').focus({preventScroll:true});
    }
    note.textContent=payload.select_file?'File selected. Check the terms before deciding.':'Decision saved.';
  } catch {note.textContent='Could not verify the result. Reopen review and check before trying again.';}
}
function approvalButton(kind,key,status,label){return `<button data-approval-kind="${esc(kind)}" data-approval-key="${esc(key)}" data-approval-status="${esc(status)}">${label}</button>`;}
function renderApprovals(){
  document.getElementById('tm').innerHTML=data.translation_memory.map(e=>`<p>${esc(e.source_text)} → ${esc(e.target_text)} [${esc(e.status)}] ${approvalButton('tm',e.id,'approved','Approve')}${approvalButton('tm',e.id,'rejected','Reject')}</p>`).join('')||'No translation memory attached.';
  const panel=document.getElementById('glossary'), files=data.glossary_files;
  if(data.glossary_error){panel.textContent=data.glossary_error;return;}
  const choices=files.map(f=>`<p><bdi>${esc(f.name)}</bdi> · ${esc(f.modified)}
    ${f.name===data.glossary_file?'Selected':`<button data-file="${esc(f.name)}">Select file</button>`}</p>`).join('');
  panel.innerHTML=files.length?'File ownership is unverified for this output. '+choices:`<p>New file · <bdi>${esc(data.glossary_file)}</bdi></p>`;
  if(!data.glossary_file)return;
  const cues=new Map(data.rows.map(r=>[r.id,r]));
  panel.insertAdjacentHTML('beforeend',data.glossary.map(e=>{
    const examples=e.example_cue_ids.map(id=>cues.get(id)).filter(Boolean);
    const source=e.source_language==='auto'?'':e.source_language;
    const button=(status,label)=>approvalButton('glossary',e.row_id,status,label);
    return `<article data-row-id="${esc(e.row_id)}">
      <strong><bdi>${esc(e.source_term)}</bdi></strong> · ${esc(e.status)}
      <p>${e.suggested_target?`Suggested · <bdi>${esc(e.suggested_target)}</bdi>`:'Local candidate'}
      ${e.target_term?` · Saved rendering · <bdi>${esc(e.target_term)}</bdi>`:''}</p>
      ${examples.map(c=>`<p><small>#${esc(c.id)}</small> <bdi>${esc(c.original)}</bdi> → <bdi>${esc(c.translated)}</bdi></p>`).join('')||'<p>Unverified · no matching paired example.</p>'}
      <label>Source code <input size="8" name="source" value="${esc(source||data.glossary_source_language)}" ${source?'readonly':''}></label>
      <label>Target code <input size="8" name="target" value="${esc(e.target_language||data.glossary_target_language)}" ${e.target_language?'readonly':''}></label>
      <label>Rendering <input dir="auto" name="term" maxlength="200" value="${esc(e.target_term||e.suggested_target)}"></label>
      ${button('approved','Approve')}${button('rejected','Reject')}${button('proposed','Mark undecided')}
      <button data-reset>Cancel edits</button></article>`;
  }).join('')||'No glossary candidates.');
}
document.getElementById('approvals').addEventListener('click',event=>{
  const button=event.target.closest('button');
  if(!button)return;
  const {file,approvalKind,approvalKey,approvalStatus:status}=button.dataset;
  const revision=data.glossary_revision;
  if(file){
    if(glossaryDirty()&&!confirm('Discard unsaved glossary edits and switch files?'))return;
    return action('/api/glossary',{select_file:file,revision});
  }
  if(approvalKind==='tm')return action('/api/tm',{id:Number(approvalKey),status});
  const article=button.closest('article');
  if(button.hasAttribute('data-reset'))return article.querySelectorAll('input').forEach(i=>i.value=i.defaultValue);
  const entry=data.glossary.find(e=>e.row_id===approvalKey);
  const payload={source_term:entry.source_term,row_id:entry.row_id,status,revision};
  if(status==='approved'){
    payload.target_term=article.querySelector('[name=term]').value;
    payload.source_language=article.querySelector('[name=source]').value;
    payload.target_language=article.querySelector('[name=target]').value;
  }
  action('/api/glossary',payload);
});load();</script></body></html>"""


def make_handler(session: ReviewSession, session_token: str):
    class Handler(BaseHTTPRequestHandler):
        def _host_allowed(self) -> bool:
            host = self.headers.get("Host", "").split(":", 1)[0].strip("[]").casefold()
            return host in {"127.0.0.1", "localhost", "::1"}

        def _authorized(self) -> bool:
            cookie = self.headers.get("Cookie", "")
            return any(
                part.strip() == f"nyx_review_session={session_token}"
                for part in cookie.split(";")
            )

        def _origin_allowed(self) -> bool:
            origin = self.headers.get("Origin")
            if not origin:
                return True
            parsed = urlsplit(origin)
            return parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost", "::1"}

        def _security_boundary(self, *, mutation: bool = False) -> bool:
            if not self._host_allowed() or not self._authorized() or (mutation and not self._origin_allowed()):
                self._json(403, {"error": "forbidden"})
                return False
            return True

        def _json(self, status: int, payload: Any) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            parsed = urlsplit(self.path)
            supplied = parse_qs(parsed.query).get("token", [""])[0]
            if parsed.path == "/" and secrets.compare_digest(supplied, session_token):
                self.send_response(303)
                self.send_header("Location", "/")
                self.send_header(
                    "Set-Cookie",
                    f"nyx_review_session={session_token}; HttpOnly; SameSite=Strict; Path=/",
                )
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                return
            if not self._security_boundary():
                return
            if parsed.path == "/":
                body = REVIEW_HTML.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif parsed.path == "/api/data":
                self._json(200, session.data())
            else:
                self._json(404, {"error": "not found"})

        def do_POST(self) -> None:
            if not self._security_boundary(mutation=True):
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length > 10 * 1024 * 1024:
                    raise ValueError("review request is too large")
                payload = json.loads(self.rfile.read(length) or b"{}")
                if self.path == "/api/save":
                    self._json(200, {"path": str(session.save_request(payload))})
                elif self.path == "/api/tm":
                    session.set_tm_status(int(payload["id"]), str(payload["status"]))
                    self._json(200, {"ok": True})
                elif self.path == "/api/glossary":
                    session.glossary_action(payload)
                    self._json(200, {"ok": True})
                else:
                    self._json(404, {"error": "not found"})
            except Exception as exc:
                self._json(400, {"error": str(exc)})

        def log_message(self, _format: str, *_args: Any) -> None:
            pass
    return Handler


def serve_review(session: ReviewSession, port: int = 8765) -> None:
    token = secrets.token_urlsafe(32)
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(session, token))
    print(
        f"SubNyx review UI: http://127.0.0.1:{server.server_port}/?token={token}",
        flush=True,
    )
    server.serve_forever()
