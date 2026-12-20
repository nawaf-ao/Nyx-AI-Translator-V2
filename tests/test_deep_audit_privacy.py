import pytest
from nyx_ai_translator import core
from nyx_ai_translator.pipeline.privacy import build_privacy_receipt

@pytest.mark.parametrize("alias,key",[
    ("local:openai-compatible","custom_openai"),("local:libretranslate","libretranslate"),
    ("ollama","ollama"),("local:ollama","ollama"),("argos","argos")])
@pytest.mark.parametrize("endpoint,transfer",[("http://localhost:8000",False),
    ("http://[::1]:8000",False),("http://192.168.1.10:8000",True),
    ("https://private.example.invalid",True)])
def test_receipt_follows_configured_server_not_menu_category(alias,key,endpoint,transfer):
    cfg=core.default_config()
    cfg["providers"][key]["base_url"]=endpoint
    receipt=build_privacy_receipt(alias,[],cfg)
    assert receipt.network_transfer is transfer
    assert (receipt.destination=="this computer only") is not transfer
    assert endpoint not in str(receipt)

def test_argos_inprocess_vs_unconfigured_custom_endpoint():
    cfg=core.default_config()
    assert not build_privacy_receipt("argos",[],cfg).network_transfer
    assert build_privacy_receipt("local:openai-compatible",[],cfg).destination != "this computer only"
