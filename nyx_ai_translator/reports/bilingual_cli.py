"""Review exchange for a user or their existing agent. No credentials needed."""

import argparse
import json
from pathlib import Path
import sqlite3
import sys
from .bilingual import BilingualReview


def main(argv):
    p = argparse.ArgumentParser(prog="subnyx bilingual-review")
    p.add_argument("--source", type=Path, required=True)
    p.add_argument("--draft", type=Path, required=True)
    p.add_argument(
        "--ledger",
        type=Path,
        required=True,
        help="Private local .sqlite file containing editorial decisions",
    )
    cmd = p.add_subparsers(dest="action", required=True)
    packet = cmd.add_parser(
        "packet", help="Get the next batch for your reviewer; does not send it"
    )
    packet.add_argument("--first", type=int, default=1)
    packet.add_argument("--last", type=int)
    packet.add_argument("--limit", type=int, default=10)
    rec = cmd.add_parser("record")
    rec.add_argument("packet", type=Path)
    rec.add_argument("response", type=Path)
    dec = cmd.add_parser("decide")
    dec.add_argument("id")
    dec.add_argument("decision", choices=["accept", "reject", "keep"])
    cmd.add_parser("status")
    cmd.add_parser(
        "usage",
        help="Inspect cumulative charges and unknown reservations without sending anything",
    )
    auto = cmd.add_parser(
        "review-all",
        help="Review unchecked cues with OpenRouter. Never automatically accept edits.",
    )
    auto.add_argument("--model", help="Override the configured OpenRouter model for this review")
    auto.add_argument("--max-requests", required=True, type=int)
    auto.add_argument("--token-budget", required=True, type=int)
    auto.add_argument("--allow-paid-review", required=True, action="store_true")
    for sub in (packet, auto):
        sub.add_argument("--scope", choices=["all","flagged","range"], default="all")
        sub.add_argument("--source-language", default="")
        sub.add_argument("--target-language", default="")
        sub.add_argument("--approved-glossary", type=Path)
    auto.add_argument("--first", type=int, help="First cue to review (requires --scope range)")
    auto.add_argument("--last", type=int, help="Last cue to review (requires --scope range)")
    cmd.add_parser("export")
    acknowledge = cmd.add_parser(
        "acknowledge-rejection",
        help="After fixing a provider rejection, allow a future explicit run; sends nothing",
    )
    acknowledge.add_argument("request_id", type=int)
    cmd.add_parser("reconsider-receipt", help="Revalidate a received invalid response; unlock unresolved cues without sending").add_argument("request_id",type=int)
    args = p.parse_args(argv)
    try:
        if args.action == "review-all":
            if args.scope == "range" and args.first is None and args.last is None:
                raise ValueError("--scope range requires --first or --last. Use --scope all for the whole file.")
            if args.scope != "range" and (args.first is not None or args.last is not None):
                raise ValueError("review-all requires --scope range with --first or --last.")
            if args.first is None:
                args.first = 1
        ledger = BilingualReview(args.ledger, args.source, args.draft)
        if args.action in ("review-all","packet"):
            selected = ledger.setup_selection(args.scope, source_language=args.source_language,
                target_language=args.target_language, glossary=args.approved_glossary,
                first=args.first,last=args.last)

        def load(path):
            if path.stat().st_size > 4_000_000:
                raise ValueError("packet file exceeds size limit")
            value = json.loads(path.read_text(encoding="utf-8-sig"))
            if not isinstance(value, dict):
                raise ValueError("expected a JSON object")
            return value

        if args.action == "usage":
            from .review_dispatch import dispatch_status

            out = dispatch_status(ledger)
        elif args.action == "reconsider-receipt":
            from .review_dispatch import reconsider_receipt
            out = reconsider_receipt(ledger, args.request_id)
        elif args.action == "acknowledge-rejection":
            from .review_dispatch import acknowledge_rejection

            out = acknowledge_rejection(ledger, args.request_id)
        elif args.action == "review-all":
            from nyx_ai_translator import core
            from .review_dispatch import openrouter_sender, review_step

            model = args.model or core.load_config()["providers"]["openrouter"]["model"]
            while True:
                out = review_step(
                    ledger,
                    model=model,
                    max_requests=args.max_requests,
                    token_budget=args.token_budget,
                    sender_factory=lambda: openrouter_sender(core.load_config()),
                    selected_ids=selected,
                )
                if out["state"] != "recorded" or out["review"]["coverage_complete"]:
                    break
            print(json.dumps(out, ensure_ascii=True))
            return 0 if out["review"]["coverage_complete"] or out["state"]=="selection-checked" else 2
        elif args.action == "packet":
            out = ledger.packet(first=args.first, last=args.last, limit=args.limit, selected_ids=selected)
        elif args.action == "record":
            out = ledger.record(load(args.packet), load(args.response))
        elif args.action == "decide":
            out = ledger.decide(args.id, args.decision)
        elif args.action == "export":
            out = {"saved": str(ledger.export())}
        else:
            out = ledger.status()
        print(json.dumps(out, ensure_ascii=True))
        return 0
    except (ValueError, KeyError, OSError, sqlite3.Error) as e:
        print(json.dumps({"error": str(e)}, ensure_ascii=True), file=sys.stderr)
        return 1
