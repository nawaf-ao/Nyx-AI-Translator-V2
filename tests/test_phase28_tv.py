"""Regression checks for reply-to-sidecar integrity. No outside service or series glossary."""
import json
import shutil
import subprocess

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.pipeline import sentence_style as sf
from nyx_ai_translator.pipeline.output_guards import cutoff_suspected
from nyx_ai_translator.subtitles import parse_subtitle_text


@pytest.mark.parametrize(("src", "value", "flag"), [
    ("Krai's demands are always high,", "مطالب ", True),
    ("but I still haven't found Sitri's Slime...", "لكنني لم أعثر بعد على وحش ", True),
    ("yes", "نعم ", False), ("Did you see it?", "هل رأيته؟ ", False),
    ("I can't believe how many showed up!", "大勢来た ", False),
])
def test_cutoff_without_guessing_meaning(src, value, flag):
    assert cutoff_suspected(src, value) is flag


@pytest.mark.parametrize(("old","plain"), [
    ('إن لم يدخل أحد وي<ASS_BREAK_1>وقفها، فسيموت "تينو".','إن لم يدخل أحد ويوقفها، فسيموت "تينو".'),
    ('بما أن "ألف حيلة" قد كشفوا أمرنا بالفعل <ASS_BREAK_1>،','بما أن "ألف حيلة" قد كشفوا أمرنا بالفعل،'),
    ('وظلّ «ألف سيف» و"ليز" يواجه كلٌّ منهما الآخر <ASS_BREAK_1>','وظلّ «ألف سيف» و"ليز" يواجه كلٌّ منهما الآخر'),
])
def test_local_wrap_not_model_placed(old,plain):
    p = sf.Plan("A source sentence", [], ["<ASS_BREAK_1>"])
    result, _ = sf.restore(p,plain)
    assert result != old
    assert result.replace("<ASS_BREAK_1>", " ") == plain
    assert all(s.strip() and s.strip()[0] not in "،؟.," for s in result.split("<ASS_BREAK_1>"))


def test_embedded_wire_checkpoint_and_export(tmp_path,monkeypatch):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("ffmpeg and ffprobe required for embedded check")
    src = tmp_path/"tiny.en.srt"
    src.write_text('1\n00:00:01,000 --> 00:00:02,000\nMaya said "hello".\n\n2\n00:00:03,000 --> 00:00:04,000\nThe demands are always high,\n', encoding="utf8")
    video = tmp_path/"two.mkv"
    subprocess.run(["ffmpeg","-loglevel","error","-f","lavfi","-i","color=s=32x32:r=2:d=4",
                    "-i",str(src),"-map","0:v","-map","1:s","-c:v","mpeg4","-c:s","srt",
                    "-metadata:s:s:0","language=eng",str(video)],check=True)
    track, = core.ffprobe_subtitle_tracks(video)
    extracted = core.extract_embedded_subtitle(video,track,tmp_path)
    inputs=parse_subtitle_text(extracted.read_text(encoding="utf-8-sig"),".srt").units
    assert [u.text for u in inputs] == ['Maya said "hello".','The demands are always high,']
    cfg=core.default_config()
    cfg["providers"]["openrouter"]["api_key"]="fixture"
    cfg["general"].update(add_translator_note=False, default_quality="fast")
    requests=[]
    def send(url,payload,**kwargs):
        units=json.loads(payload["messages"][1]["content"].split("Translate all subtitle text:\n")[-1])
        ids=[str(u["id"]) for u in units]
        requests.append(ids)
        for u in units:
            assert u["text"] == inputs[int(u["id"]) - 1].text
        assert "⟦" not in payload["messages"][0]["content"] and "parentheses (…)" in payload["messages"][0]["content"]
        vals={"2":"مطالب " if sum("2" in r for r in requests)==1 else "المطالب مرتفعة دائمًا،",
              "1":'قالت (مايا) "مرحبًا".'}
        wire=json.dumps({k:v for k,v in vals.items() if k in ids},ensure_ascii=False)
        return {"choices":[{"message":{"content":wire}}],"usage":{}}
    monkeypatch.setattr(core,"json_http",send)
    cp=tmp_path/"checkpoint"
    result=core.translate_subtitle_file(extracted,"en","ar","openrouter",cfg,checkpoint_dir=cp,resume=True)
    assert sum("1" in r for r in requests)==1 and requests[-1]==["2"]
    state=json.loads(next(cp.glob("*.translate_state.json")).read_text(encoding="utf8"))["translations"]
    assert state=={"1":'قالت (مايا) "مرحبًا".',"2":"المطالب مرتفعة دائمًا،"}
    rebuilt=parse_subtitle_text(result.read_text(encoding="utf-8-sig"),".srt")
    assert [u.text.strip("\u202b\u202c") for u in rebuilt.units]==list(state.values())
    assert [(c["start"],c["end"]) for c in rebuilt.cues]==[("00:00:01,000","00:00:02,000"),("00:00:03,000","00:00:04,000")]
