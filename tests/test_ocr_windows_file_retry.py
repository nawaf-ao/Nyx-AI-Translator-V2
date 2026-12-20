from __future__ import annotations

from pathlib import Path

import pytest

from nyx_ai_translator.ocr import components


def _windows_error(code: int) -> OSError:
    error = PermissionError(f"Windows error {code}")
    error.winerror = code
    return error


@pytest.mark.parametrize("code", [5, 32, 33])
def test_retry_windows_file_action_recovers_from_supported_lock_errors(monkeypatch, code):
    calls = 0
    sleeps: list[float] = []

    def action() -> str:
        nonlocal calls
        calls += 1
        if calls < 3:
            raise _windows_error(code)
        return "ready"

    monkeypatch.setattr(
        components,
        "_is_retryable_windows_file_error",
        lambda exc: getattr(exc, "winerror", None) in {5, 32, 33},
    )
    monkeypatch.setattr(components.time, "sleep", sleeps.append)

    assert components._retry_windows_file_action(action, attempts=3, delay=0.25) == "ready"
    assert calls == 3
    assert sleeps == [0.25, 0.25]


def test_retry_windows_file_action_does_not_hide_unrelated_errors(monkeypatch):
    calls = 0

    def action() -> None:
        nonlocal calls
        calls += 1
        raise FileNotFoundError("not retryable")

    monkeypatch.setattr(components, "_is_retryable_windows_file_error", lambda exc: False)

    with pytest.raises(FileNotFoundError, match="not retryable"):
        components._retry_windows_file_action(action, attempts=5, delay=0)
    assert calls == 1


def test_retry_windows_file_action_raises_after_bounded_attempts(monkeypatch):
    calls = 0

    def action() -> None:
        nonlocal calls
        calls += 1
        raise _windows_error(32)

    monkeypatch.setattr(components, "_is_retryable_windows_file_error", lambda exc: True)

    with pytest.raises(PermissionError):
        components._retry_windows_file_action(action, attempts=4, delay=0)
    assert calls == 4


@pytest.mark.parametrize(
    ("attempts", "delay", "message"),
    [(0, 0, "attempts"), (1, -0.1, "delay")],
)
def test_retry_windows_file_action_rejects_invalid_policy(attempts, delay, message):
    with pytest.raises(ValueError, match=message):
        components._retry_windows_file_action(lambda: None, attempts=attempts, delay=delay)


def test_locked_helper_cleanup_is_best_effort_only_for_transient_windows_errors(monkeypatch):
    monkeypatch.setattr(
        components,
        "_remove_tree_with_windows_retry",
        lambda path: (_ for _ in ()).throw(_windows_error(33)),
    )
    monkeypatch.setattr(components, "_is_retryable_windows_file_error", lambda exc: True)

    components._best_effort_remove_locked_helper(Path("used-helper"))


def test_locked_helper_cleanup_keeps_unrelated_errors_visible(monkeypatch):
    monkeypatch.setattr(
        components,
        "_remove_tree_with_windows_retry",
        lambda path: (_ for _ in ()).throw(FileNotFoundError("unexpected")),
    )
    monkeypatch.setattr(components, "_is_retryable_windows_file_error", lambda exc: False)

    with pytest.raises(FileNotFoundError, match="unexpected"):
        components._best_effort_remove_locked_helper(Path("used-helper"))


def test_managed_runtime_generation_bypasses_legacy_layout(tmp_path, monkeypatch):
    legacy = (
        tmp_path
        / "runtime"
        / components.WINDOWS_TESSERACT.version
        / "tesseract.exe"
    )
    legacy.parent.mkdir(parents=True)
    legacy.write_bytes(b"legacy")
    checked: list[Path] = []

    monkeypatch.setattr(components.shutil, "which", lambda name: None)
    monkeypatch.setattr(
        components,
        "_is_file_with_windows_retry",
        lambda path: checked.append(path) or False,
    )

    assert components.find_tesseract_runtime(tmp_path) is None
    assert legacy not in checked
    assert checked[0].parent.name == components.WINDOWS_TESSERACT_RUNTIME_LAYOUT


def test_private_helper_cleanup_never_expands_its_snapshot(tmp_path):
    from nyx_ai_translator.storage import ownership

    helper = tmp_path / "helper"
    helper.mkdir()
    generated = helper / "7z.exe"
    generated.write_bytes(b"synthetic")
    plan = ownership.scan(helper)
    generated.rename(tmp_path / "original")
    generated.write_bytes(b"user")
    (helper / "notes").write_bytes(b"keep")
    components._best_effort_remove_locked_helper(plan)
    assert generated.read_bytes() == b"user"
    assert (helper / "notes").read_bytes() == b"keep"
