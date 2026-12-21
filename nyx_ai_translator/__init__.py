"""Nyx-AI-Translator public package with lazy application metadata."""

from typing import Any

__all__ = ["APP_NAME", "DISPLAY_NAME", "VERSION", "__version__"]


def __getattr__(name: str) -> Any:
    if name == "__version__":
        from . import core
        return core.VERSION
    if name in {"APP_NAME", "DISPLAY_NAME", "VERSION"}:
        from . import core
        return getattr(core, name)
    raise AttributeError(name)
