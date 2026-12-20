"""Synthetic filesystem probes for Phase 31b. No paths outside the test tree."""
import os
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

from phase31_support import inventory


def link_directory(target: Path, link: Path) -> None:
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)
    assert link.samefile(target)


def victim_tree(root: Path) -> dict[str, str]:
    root.mkdir(parents=True, exist_ok=True)
    (root / "sentinel").write_bytes(b"private synthetic data")
    return inventory(root)


def managed_cache(root: Path) -> Path:
    from nyx_ai_translator.ocr.cache import cache_paths
    from phase31_support import FIXTURES

    metadata, text = cache_paths(root, "a" * 64)
    metadata.parent.mkdir(parents=True, exist_ok=True)
    metadata.write_bytes(b'{"cache_schema":2,"cues":[]}')
    text.write_bytes((FIXTURES / "ten.srt").read_bytes())
    return text


def managed_download(root: Path, monkeypatch) -> Path:
    from dataclasses import replace
    from nyx_ai_translator.ocr import components

    data = b"synthetic"
    from hashlib import sha256
    spec = replace(components.WINDOWS_7ZIP_X64, size=len(data), digest=sha256(data).hexdigest())
    monkeypatch.setattr(components, "WINDOWS_7ZIP_X64", spec)
    path = root / "downloads" / Path(spec.url).name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


@contextmanager
def isolated_worker(tmp_path: Path, script: str):
    """Inherit the fixture profile and failing vault. Only run supplied local probes."""
    for name in ("APPDATA", "LOCALAPPDATA", "HOME", "USERPROFILE", "XDG_CONFIG_HOME", "XDG_DATA_HOME"):
        assert Path(os.environ[name]).resolve().is_relative_to(tmp_path.parent.resolve())
    assert os.environ["PYTHON_KEYRING_BACKEND"] == "keyring.backends.fail.Keyring"
    # A Windows venv launcher delegates to a second Python process. Target
    # the actual interpreter so terminate/kill tests stop the lease owner.
    executable = Path(sys.base_prefix) / "python.exe" if os.name == "nt" else Path(sys.executable)
    bootstrap = "import sys; sys.path[:0] = sys.argv[1:]\n"
    with subprocess.Popen(
        [str(executable), "-I", "-B", "-c", bootstrap + script, str(Path(__file__).parents[1]),
         str(Path(sys.prefix) / "Lib" / "site-packages")],
        cwd=tmp_path, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    ) as process:
        try:
            yield process
        finally:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=15)


def translate_ten(source, *, before_return=None, **options):
    """Translate only synthetic units through an injected identity translator."""
    import pytest
    from nyx_ai_translator import core
    from phase31_support import estimate_guard

    translate = core.translate_subtitle_file
    cfg = core.default_config()
    cfg["general"].update(add_translator_note=False, default_quality="fast",
                          rtl_ass_auto_direction=False)
    cfg["general"].update(options.pop("general", {}))

    def inject(units, *args, **kwargs):
        assert len(units) == 10
        if before_return:
            before_return()
        return {unit.id: unit.text for unit in units}

    with estimate_guard(), pytest.MonkeyPatch.context() as patch:
        patch.setattr(core, "translate_units", inject)
        patch.setattr(core, "config_dir", lambda: source.parent / "config")
        return translate(source, "en", "fr", "free", cfg, **options)
