import pytest
from nyx_ai_translator import core

@pytest.mark.parametrize("category,action",[("rate-limit","quota"),("authentication","credentials"),("connection","health")])
def test_cli_provider_failure_suggests_relevant_recovery(category, action):
    assert action in core._translation_failure_tip(core.ProviderError(category,"test"))
    assert "install" not in core._translation_failure_tip(core.ProviderError(category,"test"))
