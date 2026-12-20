"""Local playback view of the existing bilingual ledger; never dispatch a reviewer."""
from dataclasses import replace
from nyx_ai_translator.reports.review_layout import display_text


def playback_action(ledger, player, payload):
    track = payload["track_id"]
    if player.selected_id != track:
        raise ValueError("Select the matching translated subtitle in playback.")
    doc = player.document(track)
    if (doc.source_path.resolve() != ledger.session.output_path
            or doc.source_fingerprint != ledger.session._input_hashes[1]
            or getattr(getattr(doc, "document", None), "interpretation", "") != ledger.session.output_doc.interpretation):
        raise ValueError("The playback track does not match the reviewed draft.")
    if doc.dirty:
        raise ValueError("Save your manual edits separately before reviewing this draft.")
    action = payload["action"]
    if action != "playback-status" and payload.get("snapshot") != ledger.key:
        raise ValueError("Review snapshot changed; reload the suggestions.")
    if action == "playback-export":
        return {"path": str(ledger.export())}
    aligned = ledger.session._aligned
    if action == "playback-decide":
        key = payload["id"]
        if key not in aligned or aligned[key].id != payload["cue_id"]:
            raise ValueError("Suggestion does not belong to this playback cue.")
        status = ledger.decide(key, payload["decision"])
    else:
        status = ledger.status()
    rows = []
    def display(unit, text):
        return display_text(replace(unit, text=text, original_text=text), ledger.session.output_doc.format)
    def original(key):
        unit = ledger.session.source_doc.units[ledger.index[key]]
        return display_text(unit, ledger.session.source_doc.format)
    for finding in status["proposals"]:
        key = finding["id"]
        rows.append({**finding, "cue_id": aligned[key].id,
                     "source": original(key), "draft": display(aligned[key], finding["draft"]),
                     "replacement": display(aligned[key], finding["replacement"])})
    for key in status["uncertain_ids"] + status["uncertain_kept"]:
        rows.append({"id": key, "cue_id": aligned[key].id, "linked_ids": [key],
                     "source": original(key),
                     "draft": display(aligned[key], aligned[key].text), "replacement": None,
                     # Owner decision 2026-12-05: no clear evidence is normal; the draft stays, checking is optional.
                     "optional": True,
                     "decision": "keep" if key in status["uncertain_kept"] else None})
    return {"snapshot": ledger.key, "ledger_path": str(ledger.database),
            "checked": status["checked"], "eligible": status["eligible"],
            "exportable": (status["coverage_complete"] or ledger.scope_checked())
            and not any(r["decision"] is None and not r.get("optional") for r in rows),
            "findings": sorted(rows, key=lambda r: ledger.index[r["id"]])}
