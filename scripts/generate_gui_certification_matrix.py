"""Write the registry-derived Phase 8 Gate 11 core matrix as JSON and CSV."""

from __future__ import annotations

import argparse
import csv
import json
import time
from pathlib import Path

from nyx_ai_translator import core
from nyx_ai_translator.gui.certification import generate_core_matrix


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", type=Path, required=True)
    parser.add_argument("--csv", type=Path, required=True)
    parser.add_argument("--fixtures-cases", type=Path, help="Bind the plan to frozen fixtures for reconciliation")
    args = parser.parse_args()
    rows = generate_core_matrix(core.load_config(), args.fixtures_cases)
    args.json.parent.mkdir(parents=True, exist_ok=True)
    args.csv.parent.mkdir(parents=True, exist_ok=True)
    plan = {"schema": 2, "version": core.VERSION, "created_at": time.time(), "count": len(rows), "rows": rows}
    args.json.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    with args.csv.open("w", encoding="utf-8-sig", newline="") as handle:
        fields = ("case_id", "provider_slug", "provider_value", "provider_label", "certification", "readiness", "expected", "status", "attempt_directory", "detail", "input_slug", "input_mode", "input_fixture", "input_image_based", "input_embedded")
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            flat = {key: row[key] for key in fields if key in row}
            flat.update({f"input_{key}": value for key, value in row["input"].items()})
            writer.writerow(flat)
    print(f"Generated {len(rows)} GUI certification cases")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
