from pathlib import Path

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.gui.contracts import GuiJobSpec, OcrJobOptions
from nyx_ai_translator.gui.jobs import GuiJobService


@pytest.fixture
def jobs(tmp_path: Path):
    service = GuiJobService(core.default_config, db_path=tmp_path / "jobs.sqlite")
    try:
        yield service
    finally:
        service.shutdown()


@pytest.mark.parametrize(
    ("filename", "mode"), [("episode.mkv", "video"), ("episode.MKV", "video"),
                           ("clip.mp4", "video"), ("track.srt", "subtitle"),
                           ("track.ASS", "subtitle"), ("image.sup", "subtitle")],
)
def test_default_file_mode_is_resolved_and_persisted(jobs, tmp_path, filename, mode):
    path = tmp_path / filename
    path.touch()
    spec = GuiJobSpec(input_path=str(path), provider="free")
    job = jobs.submit(spec, enqueue=False)
    assert jobs.refresh(job.id).spec.input_mode == mode
    assert spec.input_mode == "auto"


def test_auto_recognizes_embedded_ocr_but_requires_external_ocr_language(jobs, tmp_path):
    ocr = OcrJobOptions(enabled=True, language="auto")
    for name in ("show.mkv", "image.sup"):
        (tmp_path / name).touch()
    video = jobs.submit(GuiJobSpec(input_path=str(tmp_path / "show.mkv"), ocr=ocr), enqueue=False)
    assert video.spec.input_mode == "video"
    with pytest.raises(ValueError, match="confirm the visible image"):
        jobs.submit(GuiJobSpec(input_path=str(tmp_path / "image.sup"), ocr=ocr), enqueue=False)


def test_auto_does_not_expand_a_folder_job_or_override_explicit_mode(jobs, tmp_path):
    path = tmp_path / "show.mkv"
    path.touch()
    for invalid in (GuiJobSpec(input_path=str(tmp_path)), GuiJobSpec(input_path=str(tmp_path / "missing.mkv")),
                    GuiJobSpec(input_path=str(path), input_mode="subtitle")):
        with pytest.raises(ValueError):
            jobs.submit(invalid, enqueue=False)
