"""Local constrained decoding must agree with both forms of the Nyx prompt."""
from types import SimpleNamespace
import json
import pytest
from nyx_ai_translator.providers.backends import translate_ollama
from nyx_ai_translator.providers.protocol import parse_json_mapping
from nyx_ai_translator.models import TranslationUnit

@pytest.mark.parametrize("summary,terms", [(False,False),(True,False),(False,True),(True,True)])
def test_ollama_structured_response_contract(summary, terms):
    captured = []
    state = SimpleNamespace(rolling_summary=summary, term_proposals=terms, accept_metadata=lambda *a: None)
    def post(url, payload, **kwargs):
        schema=payload["format"]
        captured.append(schema)
        array=schema["properties"]["translations"] if summary or terms else schema
        assert array["items"]["properties"]["id"]["enum"] == ["1","2"]
        assert array["minItems"] == array["maxItems"] == 2
        assert array["items"]["required"] == ["id","text"]
        content=[{"id":"2","text":"مرحبا"},{"id":"1","text":"أهلا"}]
        if summary or terms:
            assert ("scene_summary" in schema["properties"]) == summary
            assert ("proposed_terms" in schema["properties"]) == terms
            content={"translations":content}
        return {"message":{"content":json.dumps(content)}}
    units=[TranslationUnit(str(i),"Hello","Hello") for i in [1,2]]
    assert translate_ollama(units,"en","ar",{"providers":{"ollama":{}}},json_http=post,
        translation_prompt=lambda *a,**kw:[],parse_json_mapping=parse_json_mapping,
        context_state=state) == {"1":"أهلا","2":"مرحبا"}
    assert len(captured)==1
