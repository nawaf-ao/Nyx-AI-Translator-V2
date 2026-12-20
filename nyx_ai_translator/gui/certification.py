"""Registry-derived final GUI certification matrix."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
from pathlib import Path
from typing import Any

from nyx_ai_translator.gui.contracts import GuiJobSpec
from nyx_ai_translator.gui.jobs import GuiJobService
from nyx_ai_translator.gui.providers import public_routes
from nyx_ai_translator.providers.routing import authorized_route


@dataclass(frozen=True)
class CertificationInput:
    slug: str
    mode: str
    fixture: str
    image_based: bool = False
    embedded: bool = False


CORE_CERTIFICATION_INPUTS = (
    CertificationInput("external-srt", "subtitle", "tiny.en.srt"),
    CertificationInput("external-ass", "subtitle", "tiny.en.ass"),
    CertificationInput("external-ssa", "subtitle", "tiny.en.ssa"),
    CertificationInput("external-vtt", "subtitle", "tiny.en.vtt"),
    CertificationInput("external-pgs", "subtitle", "tiny-pgs.en.sup", image_based=True),
    CertificationInput("embedded-srt", "video", "embedded-srt.mkv", embedded=True),
    CertificationInput("embedded-ass", "video", "embedded-ass.mkv", embedded=True),
    CertificationInput("embedded-pgs", "video", "embedded-pgs.mkv", image_based=True, embedded=True),
)


def sha256(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def source_fixture(fixtures: Path, input_slug: str, filename: str) -> Path:
    direct = fixtures / filename
    if direct.is_file():
        return direct
    candidates = sorted(fixtures.glob(f"{input_slug}__*/{filename}"))
    if not candidates or len({sha256(path) for path in candidates}) != 1:
        raise ValueError(f"Missing or inconsistent frozen fixture for {input_slug}")
    return candidates[0]


def expected_outcome(readiness: str) -> str:
    blocked = readiness.startswith("needs ") or readiness in {"disabled", "configuration unknown"}
    return "preflight-block" if blocked else "real-output"


def generate_core_matrix(cfg: dict[str, Any], fixtures: Path | None = None) -> list[dict[str, Any]]:
    routes = public_routes(cfg)
    settings = GuiJobService._configured_copy(GuiJobSpec(input_path=CORE_CERTIFICATION_INPUTS[0].fixture), cfg)
    bindings = {r["slug"]: authorized_route(r["value"], settings) for r in routes}
    rows: list[dict[str, Any]] = []
    for input_spec in CORE_CERTIFICATION_INPUTS:
        digest = sha256(source_fixture(fixtures, input_spec.slug, input_spec.fixture)) if fixtures else None
        reference = None
        if fixtures and input_spec.embedded and not input_spec.image_based:
            ext = input_spec.slug.split("-")[1]
            reference = sha256(source_fixture(fixtures, "external-" + ext, "tiny.en." + ext))
        for route in routes:
            binding = bindings[route["slug"]]
            model = binding["model"]
            if binding["provider"] == "gemini" and model:
                model = model.removeprefix("models/")
            rows.append({
                "case_id": f"{input_spec.slug}__{route['slug']}",
                "fixture_sha256": digest, "reference_sha256": reference,
                "resolved_provider": binding["provider"],
                "route_signature": binding["signature"],
                "model_sha256": model_digest(model),
                "input": asdict(input_spec),
                "provider_slug": route["slug"],
                "provider_value": route["value"],
                "provider_label": route["label"],
                "certification": route["certification"],
                "readiness": route["readiness"],
                "expected": expected_outcome(route["readiness"]),
                "status": "pending",
                "attempt_directory": "",
                "detail": "",
            })
    return rows


def model_digest(model: str | None) -> str | None:
    # Custom model identifiers can contain private deployment names or credentials.
    return hashlib.sha256(model.encode()).hexdigest() if model else None
