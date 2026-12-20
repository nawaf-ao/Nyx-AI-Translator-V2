"""Phase 24 Gate 1: benchmark gender cases (who is spoken to, in what gender and number)."""

from __future__ import annotations

import json

import pytest

from nyx_ai_translator.benchmark import cli
from nyx_ai_translator.benchmark.cases import (
    LabelCache, agreement, case_of, cases_report, correct_arabic, label_items, pair_of,
)
from nyx_ai_translator.benchmark.dataset import BenchmarkItem
from nyx_ai_translator.benchmark.scoring import Spend


def _item(item_id, source, output, *, label="control", reference=None, failure_type="none", speaker=""):
    return BenchmarkItem(item_id=item_id, source_set="s", episode="e", cue="1", source=source, nyx_output=output,
                         label=label, severity="major" if label != "control" else "none", failure_type=failure_type,
                         failure_type_basis="test", speaker=speaker, reference=reference, split="dev")


@pytest.mark.parametrize(("addressee", "speaker", "dependent", "case"), [
    ("dual", "m", True, "dual"), ("fpl", "unknown", True, "fem_plural"), ("mpl", "f", True, "masc_plural"),
    ("f", "m", True, "M->F"), ("m", "unknown", True, "?->M"), ("unknown", "m", True, "addressee_unknown"),
    ("none", "m", True, "other_gender"), ("none", "unknown", False, "not_gender"),
])
def test_case_cells(addressee, speaker, dependent, case):
    assert case_of(addressee, speaker, dependent) == case


def test_pairs():
    assert pair_of("M->M") == pair_of("F->F") == "same_gender_pair"
    assert pair_of("M->F") == pair_of("F->M") == "opposite_gender_pair"
    assert pair_of("?->F") is None and pair_of("dual") is None


def test_labeller_reads_the_correct_arabic_and_caches(tmp_path):
    wrong = _item("w1", "Did you eat?", "هل أكلتِ؟", label="corrected", reference="هل أكلتَ؟", failure_type="gender")
    good = _item("c1", "Come here, you two.", "تعاليا إلى هنا.")
    assert correct_arabic(wrong) == "هل أكلتَ؟" and correct_arabic(good) == "تعاليا إلى هنا."
    seen = []

    def labeller(messages):
        rows = json.loads(messages[-1]["content"])
        seen.extend(row[5] for row in rows)
        return [[0, "m", "unknown", "yes", "masc verb"], [1, "dual", "unknown", "yes", "dual imperative"]], {"cost": 0.001}

    cache = LabelCache(tmp_path / "cases.jsonl")
    labels = label_items([wrong, good], model="m1", cache=cache, labeller=labeller, spend=Spend(cap_usd=1))
    assert seen == ["هل أكلتَ؟", "تعاليا إلى هنا."]  # the correction, never the wrong draft
    assert labels["w1"]["case"] == "?->M" and labels["c1"]["case"] == "dual"
    again = label_items([wrong, good], model="m1", cache=LabelCache(tmp_path / "cases.jsonl"), labeller=None,
                        spend=Spend(cap_usd=0))
    assert again.keys() == labels.keys()  # free on rerun


def test_malformed_label_is_left_for_the_next_run(tmp_path):
    item = _item("c1", "Hi.", "مرحبًا.")
    labels = label_items([item], model="m1", cache=LabelCache(tmp_path / "c.jsonl"),
                         labeller=lambda _m: ([[0, "both", "x", "yes", ""]], {"cost": 0.0}), spend=Spend(cap_usd=1))
    assert labels == {}


def test_spend_cap_is_enforced_before_sending(tmp_path):
    with pytest.raises(RuntimeError, match="cap"):
        label_items([_item("c1", "Hi.", "مرحبًا.")], model="m1", cache=LabelCache(tmp_path / "c.jsonl"),
                    labeller=lambda _m: ([], {}), spend=Spend(cap_usd=0.001))


def test_agreement_and_kappa():
    a = {str(i): {"case": c, "addressee": c, "speaker": "unknown"} for i, c in enumerate("mmff")}
    b = {str(i): {"case": c, "addressee": c, "speaker": "unknown"} for i, c in enumerate("mmfm")}
    out = agreement(a, b)
    assert out["items"] == 4 and out["case_agreement"] == 0.75 and 0 < out["case_kappa"] < 1


def test_report_counts_cases_pairs_and_the_local_check():
    items = [_item("w1", "You did it, sister!", "لقد فعلتها يا أختي!", label="corrected",
                   reference="لقد فعلتِها يا أختي!", failure_type="gender"),
             _item("c1", "Thanks, Dad.", "شكرًا يا أبي.")]
    labels = {"w1": {"case": "?->F"}, "c1": {"case": "F->M"}}
    results = {"w1": {"candidate": "S", "baseline": "S"}, "c1": {"candidate": "G", "baseline": "G"}}
    report = cases_report(items, labels, results)
    assert report["?->F"]["wrong_lines"] == 1 and report["?->F"]["still_wrong"] == 1
    assert report["F->M"]["controls"] == 1 and report["opposite_gender_pair"]["controls"] == 1
    assert report["all_gender_cases"]["wrong_lines"] == 1 and report["all_gender_cases"]["controls"] == 1


def test_cli_lists_the_new_commands():
    parser = cli._parser()
    assert parser.parse_args(["label-cases", "--data", "x"]).max_usd == 0.0
    assert parser.parse_args(["cases", "--data", "x"]).arm == "stored"
