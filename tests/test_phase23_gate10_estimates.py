"""Phase 23 Gate 10: CLI/MCP estimates count per-request prompts and JSON answers; Best keeps its review source."""
from pathlib import Path

from nyx_ai_translator import core
from nyx_ai_translator.pipeline import best_review


def _units(n: int) -> list:
    out = []
    for i in range(n):
        u = core.TranslationUnit(str(i + 1), "Sonoko, what did you tell her about our case?", "")
        u.tags["__start__"] = f"0:00:{i:02d}.00"
        u.tags["__end__"] = f"0:00:{i:02d}.90"
        out.append(u)
    return out


def test_estimate_counts_every_request_and_prompt_model_answers():
    units = _units(40)
    est = core.estimate_translation(units)
    content = (sum(len(u.text) for u in units) + 3) // 4
    assert est["estimated_requests"] >= 1
    assert est["estimated_input_tokens"] == content + est["estimated_requests"] * core.ESTIMATE_PROMPT_OVERHEAD_TOKENS
    assert est["estimated_output_tokens"] >= 40 * core.ESTIMATE_OUTPUT_TOKENS_PER_CUE
    # Smaller batches (Refined) mean more requests, never fewer.
    assert core.estimate_translation(units, batch_token_budget=100)["estimated_requests"] >= est["estimated_requests"]


def test_best_estimate_adds_the_full_review_like_the_gui():
    units = _units(25)
    plain = core.estimate_translation(units, quality="refined")
    best = core.estimate_translation(units, quality="best", cfg={})
    review = best_review.review_estimate(25, {})
    assert best["best_quality"] == review and review["review_requests"] == 3
    assert best["estimated_requests"] == plain["estimated_requests"] + 3
    assert best["estimated_input_tokens"] == plain["estimated_input_tokens"] + review["review_input_tokens"]


def test_derived_source_is_kept_for_review(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "app")
    temp = tmp_path / "tmp" / "extracted.ass"
    temp.parent.mkdir()
    temp.write_bytes(b"[Script Info]\n")
    kept = best_review.keep_review_source(temp)
    assert kept.is_file() and kept.read_bytes() == temp.read_bytes()
    assert kept.parent == tmp_path / "app" / "bilingual-reviews" / "sources"
    temp.unlink()
    assert best_review.keep_review_source(kept).is_file()
    assert Path(kept).exists()
