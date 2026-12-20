"""Local GUI contracts and application components for Nyx-AI-Translator."""

from .contracts import (
    CLI_GUI_PARITY,
    GUI_SCHEMA_VERSION,
    GuiEvent,
    GuiJobSpec,
    JobState,
    OcrJobOptions,
    can_transition,
)

__all__ = [
    "CLI_GUI_PARITY",
    "GUI_SCHEMA_VERSION",
    "GuiEvent",
    "GuiJobSpec",
    "JobState",
    "OcrJobOptions",
    "can_transition",
]
