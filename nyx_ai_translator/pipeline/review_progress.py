"""Text-free semantic review reservations in the existing translation checkpoint."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from nyx_ai_translator.pipeline.checkpoint import AMBIGUOUS_NOTICE, RetiredCheckpoint


@dataclass
class ReviewProgress:
    outcomes: list[dict[str, str]] = field(default_factory=list)
    previous: dict[tuple[str, str], str] = field(default_factory=dict)
    stopped: str = ""
    retry: tuple[str, str] | None = None

    @classmethod
    def restore(cls, checkpoint: dict[str, Any], cue_ids: set[str], cfg: dict[str, Any]) -> ReviewProgress:
        """Every spent pass needs an outcome, including rejected attempts.

        A pre-outcome checkpoint with a positive count cannot identify which
        requests reached the provider. Leave that file untouched.
        """
        saved = checkpoint.get("context_metadata", {}).get("review_outcomes", [])
        limit = int(cfg["general"].get("review_max_cues") or 0)
        if (not isinstance(saved, list) or len(saved) != checkpoint.get("review_cue_passes", 0)
                or (limit and len(saved) > limit)
                or (saved and checkpoint["translations"].keys() != cue_ids)):
            raise RetiredCheckpoint(AMBIGUOUS_NOTICE)
        progress = cls(outcomes=saved)
        terminal = None
        for row in saved:
            if (not isinstance(row, dict) or row.keys() != {"id", "pass", "state"}
                    or not all(isinstance(value, str) for value in row.values())):
                raise RetiredCheckpoint(AMBIGUOUS_NOTICE)
            uid, phase, state = row["id"], row["pass"], row["state"]
            key = uid, phase
            if (uid not in cue_ids or phase not in {"ordinary", "strict"}
                    or state not in {"reserved", "accepted", "strict-needed", "skipped", "quota", "rejected"}
                    or (phase == "strict" and (state == "strict-needed"
                        or progress.previous.get((uid, "ordinary")) != "strict-needed"))):
                raise RetiredCheckpoint(AMBIGUOUS_NOTICE)
            # A definite rejection may only be followed by a new reservation
            # for that same pass. A lost reply may never be followed by one.
            if terminal is not None:
                if terminal != key or progress.previous[terminal] == "reserved":
                    raise RetiredCheckpoint(AMBIGUOUS_NOTICE)
            elif key in progress.previous:
                raise RetiredCheckpoint(AMBIGUOUS_NOTICE)
            progress.previous[key] = state
            terminal = key if state in {"reserved", "quota", "rejected"} else None
        if terminal is not None:
            reason = progress.previous[terminal]
            progress.stopped = "delivery-uncertain" if reason == "reserved" else reason
            if (reason != "reserved" and (cfg.get("_runtime") or {}).get("retry_rejected_review") is True
                    and (not limit or len(saved) < limit)):
                progress.retry = terminal
        return progress
