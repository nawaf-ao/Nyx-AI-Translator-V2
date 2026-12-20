#!/usr/bin/env python3
"""Compatibility launcher for existing Nyx-AI-Translator commands/imports."""

from pathlib import Path


_CORE_PATH = Path(__file__).with_name("nyx_ai_translator") / "core.py"
exec(compile(_CORE_PATH.read_bytes(), str(_CORE_PATH), "exec"), globals(), globals())
