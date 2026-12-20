"""``nyx-translator benchmark``: import, verify, score and reproduce the private benchmark."""

from __future__ import annotations

import argparse
from decimal import Decimal, InvalidOperation
import hashlib
import json
import sys
from pathlib import Path

from .dataset import DEFAULT_CAP, SOURCE_NAMES, import_benchmark, load_items, verify_benchmark
from .scoring import (
    DEFAULT_JUDGE, BenchmarkInputError, BenchmarkStop, cache_evidence, calibrate, coverage, load_candidates, openrouter_judge,
    reproduce_phase21, score, seed_cache_from_phase21,
)

DEFAULT_LABELLER = "openai/gpt-6-luna"


def _cap(value: str) -> Decimal:
    try:
        cap = Decimal(value)
        if cap.is_finite() and cap >= 0:
            return cap
    except InvalidOperation:
        pass
    raise argparse.ArgumentTypeError("choose a finite nonnegative spending limit")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="nyx-translator benchmark",
        description="Private real-corrections benchmark. Data stays in the folder you choose; never distribute it.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    imp = sub.add_parser("import", help="build items.jsonl + manifest.json from private evidence")
    imp.add_argument("--evidence-root", type=Path, required=True,
                     help="Nyx checkout whose .certification and sibling evidence folders hold the sources")
    imp.add_argument("--out", type=Path, required=True, help="private benchmark folder (outside the distributable)")
    imp.add_argument("--sources", type=Path, help="private JSON file mapping source name to folder")
    imp.add_argument("--source", action="append", metavar="NAME=PATH",
                     help=f"source folder relative to the evidence root (repeatable); names: {', '.join(SOURCE_NAMES)}")
    imp.add_argument("--cap", type=int, default=DEFAULT_CAP, help="max corrected items per Dragon Ball series")
    ver = sub.add_parser("verify", help="re-import from the recorded evidence and compare every hash (no writes)")
    ver.add_argument("--data", type=Path, required=True)
    sc = sub.add_parser("score", help="blind-score an arm; cached judgements are free")
    sc.add_argument("--data", type=Path, required=True)
    sc.add_argument("--arm", required=True, help="report name, e.g. stored, luna-review")
    candidates_help = "JSON item_id -> text. Missing and blank entries are unscored. Omit the file for stored output."
    sc.add_argument("--candidates", type=Path, help=candidates_help)
    sc.add_argument("--split", choices=("dev", "heldout", "all"), default="dev")
    sc.add_argument("--source-set", action="append", help="limit to source sets (repeatable)")
    sc.add_argument("--limit", type=int, help="shared sample size across arms (zero selects no items)")
    sc.add_argument("--judge-model", default=DEFAULT_JUDGE)
    spend_help = ("Invocation spending cap (default 0: cached judgements only). Unscored pairs can be "
                  "charged again on a later paid run, including identical texts with conflicting grades.")
    sc.add_argument("--max-usd", type=_cap, default=Decimal(0), help=spend_help)
    st = sub.add_parser("stats", help="item counts per source, split, label and failure type")
    st.add_argument("--data", type=Path, required=True)
    cal = sub.add_parser("calibrate", help="measure a judge on known-wrong drafts, their fixes and good cues")
    cal.add_argument("--data", type=Path, required=True)
    cal.add_argument("--judge-model", default=DEFAULT_JUDGE)
    cal.add_argument("--max-usd", type=_cap, default=Decimal(0), help=spend_help)
    chk = sub.add_parser("address-check", help="measure the local speaker/addressee check (no provider calls)")
    chk.add_argument("--data", type=Path, required=True)
    chk.add_argument("--split", choices=("dev", "heldout", "all"), default="dev")
    lab = sub.add_parser("label-cases", help="label each item's gender case (who is spoken to); cached labels are free")
    lab.add_argument("--data", type=Path, required=True)
    lab.add_argument("--model", default=DEFAULT_LABELLER)
    lab.add_argument("--split", choices=("dev", "heldout", "all"), default="all")
    lab.add_argument("--max-usd", type=_cap, default=Decimal(0))
    lab.add_argument("--cross-check", help="second labeller model: label a mixed sample and report agreement")
    cas = sub.add_parser("cases", help="report an arm and the local address check per gender case (cached only)")
    cas.add_argument("--data", type=Path, required=True)
    cas.add_argument("--arm", default="stored")
    cas.add_argument("--candidates", type=Path, help=candidates_help)
    cas.add_argument("--split", choices=("dev", "heldout", "all"), default="dev")
    cas.add_argument("--model", default=DEFAULT_LABELLER, help="labeller whose labels to use")
    cas.add_argument("--judge-model", default=DEFAULT_JUDGE)
    rep = sub.add_parser("phase21-check", help="recompute the recorded Phase 21 profiles from stored judgements")
    rep.add_argument("--evidence-root", type=Path, required=True)
    seed = sub.add_parser("seed-phase21", help="load stored Phase 21 judgements into the cache (free)")
    seed.add_argument("--data", type=Path, required=True)
    seed.add_argument("--evidence-root", type=Path, required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        result = _run(args)
    except BenchmarkStop as exc:
        result = {"ok": False, "error": str(exc), "spend": exc.spend}
    except BenchmarkInputError as exc:
        from nyx_ai_translator.security import redact_text
        result = {"ok": False, "error": redact_text(exc)}
    except (ValueError, KeyError, OSError, TypeError, IndexError) as exc:
        # Ordinary exception messages can contain private paths, evidence or credentials.
        source = "--data" if hasattr(args, "data") else "--evidence-root"
        result = {"ok": False, "error": f"{type(exc).__name__} during {args.command}. Check {source} and the evidence files."}
    json.dump(result, sys.stdout, ensure_ascii=False, indent=1)
    sys.stdout.write("\n")
    return 0 if result.get("ok", True) else 1


def _run(args: argparse.Namespace) -> dict:
    if args.command == "import":
        sources: dict[str, str] = {}
        if args.sources:
            sources.update(json.loads(args.sources.read_text(encoding="utf-8")))
        for spec in args.source or []:
            name, _, path = spec.partition("=")
            sources[name] = path
        if not sources:
            raise SystemExit("give --sources FILE or --source NAME=PATH")
        result = import_benchmark(args.evidence_root, args.out, sources, args.cap)
        result = {k: result[k] for k in ("items", "items_sha256", "split_sha256", "summary")}
    elif args.command == "verify":
        result = verify_benchmark(args.data)
    elif args.command == "stats":
        from collections import Counter
        items = load_items(args.data)
        result = {
            "items": len(items),
            "by_source_split_label": dict(sorted(Counter(f"{i.source_set}/{i.split}/{i.label}" for i in items).items())),
            "failure_types_by_split": {s: dict(Counter(i.failure_type for i in items if i.split == s and i.label != "control"))
                                       for s in ("dev", "heldout")},
        }
    elif args.command == "seed-phase21":
        result = seed_cache_from_phase21(args.data, args.evidence_root)
    elif args.command == "calibrate":
        judge = None
        if args.max_usd > 0:
            from nyx_ai_translator import core
            judge = openrouter_judge(core.load_config(), args.judge_model)
        result = calibrate(args.data, judge=judge, judge_model=args.judge_model, cap_usd=args.max_usd)
    elif args.command == "address-check":
        from .checks import evaluate_address_check
        result = evaluate_address_check(load_items(args.data, args.split))
    elif args.command == "label-cases":
        result = _label_cases(args)
    elif args.command == "cases":
        result = _cases(args)
    elif args.command == "phase21-check":
        result = reproduce_phase21(args.evidence_root)
    else:
        judge = None
        if args.max_usd > 0:
            from nyx_ai_translator import core
            judge = openrouter_judge(core.load_config(), args.judge_model)
        result = score(args.data, arm=args.arm, candidates=load_candidates(args.candidates), split=args.split,
                       judge=judge, judge_model=args.judge_model, cap_usd=args.max_usd, limit=args.limit,
                       source_sets=args.source_set)
    return result


def _label_cases(args: argparse.Namespace) -> dict:
    from collections import Counter

    from .cases import LabelCache, agreement, calibration_sample, label_items
    from .scoring import Spend

    items = load_items(args.data, args.split)
    cache = LabelCache(args.data / "cases.jsonl")
    spend = Spend(cap_usd=args.max_usd)
    labeller = None
    if args.max_usd > 0:
        from nyx_ai_translator import core
        cfg = core.load_config()
        labeller = openrouter_judge(cfg, args.model)
    labels = label_items(items, model=args.model, cache=cache, labeller=labeller, spend=spend)
    result: dict = {"model": args.model, "split": args.split, "items": len(items), "labelled": len(labels),
                    "by_split_case": {s: dict(Counter(labels[i.item_id]["case"] for i in items
                                                      if i.item_id in labels and i.split == s))
                                      for s in ("dev", "heldout")}}
    canonical = json.dumps(sorted([k, v.get("case"), v.get("addressee"), v.get("speaker"), v.get("gender_dependent")]
                                  for k, v in labels.items()), ensure_ascii=False)
    result["labels_sha256"] = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    if args.cross_check:
        sample = calibration_sample(items, labels)
        second_labeller = None
        if args.max_usd > 0:
            second_labeller = openrouter_judge(cfg, args.cross_check)
        second = label_items(sample, model=args.cross_check, cache=cache, labeller=second_labeller, spend=spend)
        result["cross_check"] = {"model": args.cross_check,
                                 **agreement({i.item_id: labels[i.item_id] for i in sample}, second)}
    result["spend"] = spend.report()
    result["label_cache"] = cache.damage()
    out = args.data / "reports"
    out.mkdir(exist_ok=True)
    (out / f"cases-labels-{args.model.replace('/', '_')}.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    return result


def _cases(args: argparse.Namespace) -> dict:
    from .cases import LabelCache, cases_report, label_items
    from .scoring import JudgementCache, Spend, score_arm

    items = load_items(args.data, args.split)
    label_cache = LabelCache(args.data / "cases.jsonl")
    labels = label_items(items, model=args.model, cache=label_cache, labeller=None,
                         spend=Spend(cap_usd=0.0))
    candidates = load_candidates(args.candidates)
    if candidates is None:
        candidates = {i.item_id: i.nyx_output for i in items}
    cache = JudgementCache(args.data / "judgements.jsonl")
    results = score_arm(items, candidates, arm=args.arm, cache=cache,
                        judge=None, judge_model=args.judge_model)
    result = {"arm": args.arm, "split": args.split, "labeller": args.model, "judge": args.judge_model,
              "items": len(items), "labelled": len(labels), "scored": len(results),
              "unscored": len(items) - len(results), "coverage": coverage(items, candidates),
              "label_cache": label_cache.damage(), **cache_evidence(cache, results),
              "cases": cases_report(items, labels, results, candidates)}
    out = args.data / "reports"
    out.mkdir(exist_ok=True)
    (out / f"cases-{args.arm}-{args.split}.json").write_text(json.dumps(result, ensure_ascii=False, indent=1),
                                                             encoding="utf-8")
    return result
