import pytest

from nyx_ai_translator import core
from nyx_ai_translator.gui.providers import route_for_slug
from nyx_ai_translator.reports import bilingual_cli, review_dispatch


def test_luna_recommended_but_existing_provider_choices_survive(tmp_path, monkeypatch):
    config_path = tmp_path / "config.json"
    monkeypatch.setattr(core, "config_path", lambda: config_path)
    monkeypatch.delenv("OPENROUTER_MODEL", raising=False)
    cfg = core.default_config()
    assert cfg["general"]["default_provider"] == "free"
    assert cfg["providers"]["openai"]["model"] == "gpt-4o-mini"
    assert core.provider_model_name("openrouter", cfg) == "openai/gpt-6-luna"
    core._write_config_payload(
        config_path, {"providers": {"openrouter": {"model": "vendor/chosen"}}}
    )
    saved = core.load_config()
    route = route_for_slug("ai-openrouter").public(saved)
    assert route["recommended_model"] == "openai/gpt-6-luna"
    assert route["configured_model"] == "vendor/chosen"
    assert core.provider_model_name("openrouter", saved) == "vendor/chosen"


@pytest.mark.parametrize(
    ("configured", "override", "expected"),
    [
        (None, None, "openai/gpt-6-luna"),
        ("vendor/custom", None, "vendor/custom"),
        (None, "openai/gpt-4o-mini", "openai/gpt-4o-mini"),
    ],
)
def test_review_model_selection(tmp_path, monkeypatch, configured, override, expected):
    cfg = core.default_config()
    if configured:
        cfg["providers"]["openrouter"]["model"] = configured
    monkeypatch.setattr(core, "load_config", lambda: cfg)

    def check(ledger, *, model, **kw):
        assert model == expected
        return {"state": "all-checked", "review": {"coverage_complete": True}}

    monkeypatch.setattr(review_dispatch, "review_step", check)
    for name in ("a", "b"):
        (tmp_path / f"{name}.srt").write_text(
            "1\n00:00:01,000 --> 00:00:02,000\nHello.\n", encoding="utf-8"
        )
    args = [
        "--source",
        str(tmp_path / "a.srt"),
        "--draft",
        str(tmp_path / "b.srt"),
        "--ledger",
        str(tmp_path / "l.sqlite"),
        "review-all",
        "--max-requests",
        "1",
        "--token-budget",
        "10000",
        "--allow-paid-review",
    ]
    assert bilingual_cli.main(args + (["--model", override] if override else [])) == 0
