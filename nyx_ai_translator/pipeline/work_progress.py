"""Local translation progress. One tracker per prepared input, track and target."""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Literal

from nyx_ai_translator.models import TranslationUnit
from nyx_ai_translator.pipeline.control import JobStopped


Stage = Literal["translating", "qa", "saving"]


@dataclass(frozen=True)
class WorkProgress:
    planned: int
    accepted: int
    kept: int
    stage: Stage


class AcceptedWork:
    """Keep IDs local. Only a change to the aggregate reaches the job observer."""

    def __init__(self, units: Iterable[TranslationUnit], sink: Callable[[WorkProgress], None]):
        self._eligible = {unit.id for unit in units if "__verbatim__" not in unit.tags}
        self._accepted: set[str] = set()
        self._kept: set[str] = set()
        self._sink = sink
        self._last: WorkProgress | None = None

    def merge(self, values: Mapping[str, str], unresolved: Iterable[str], stage: Stage = "translating") -> None:
        self._kept.update(uid for uid in unresolved if uid in self._eligible and uid in values)
        # Only complete scheduler merges and verified local mappings call this.
        # QA can later keep source for a previously accepted translation. Record
        # that gap independently without counting a retry or undoing work.
        self._accepted.update(uid for uid in values
                              if uid in self._eligible and uid not in self._kept and values[uid].strip())
        snapshot = WorkProgress(len(self._eligible), len(self._accepted), len(self._kept), stage)
        if snapshot == self._last:
            return
        self._last = snapshot
        try:
            self._sink(snapshot)
        except JobStopped:
            raise
        except Exception:
            # A diagnostic failure must never invalidate or replay accepted work.
            pass
