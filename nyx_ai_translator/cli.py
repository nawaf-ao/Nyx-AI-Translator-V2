"""Command-line entry point with an additive machine-oriented agent surface."""

from __future__ import annotations

import sys

from . import core


def main(argv: list[str] | None = None) -> int:
    """Dispatch ``agent`` without changing the established human CLI parser."""
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments[:1] == ["project-cast"]:
        from .projects.cast import main as cast_main
        return cast_main(arguments[1:])
    if arguments[:1] == ["series"]:
        from .projects.series import main as series_main
        return series_main(arguments[1:])
    if arguments[:1] == ["season-terms"]:
        from .projects.season_terms import main as season_terms_main
        return season_terms_main(arguments[1:])
    if arguments[:1] == ["cast-draft"]:
        from .projects.cast_draft import main as cast_draft_main
        return cast_draft_main(arguments[1:])
    if arguments and arguments[0]=="bilingual-review":
        from .reports.bilingual_cli import main as bilingual_main
        return bilingual_main(arguments[1:])
    if arguments[:1] == ["benchmark"]:
        from .benchmark.cli import main as benchmark_main
        return benchmark_main(arguments[1:])
    if arguments and arguments[0] == "agent":
        from .agent.cli import main as agent_main

        return agent_main(arguments[1:])
    return core.main(arguments)


__all__ = ["main"]
