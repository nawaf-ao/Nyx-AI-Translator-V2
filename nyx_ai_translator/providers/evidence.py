"""Provider routes and their historical qualification evidence."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Literal

from nyx_ai_translator import credentials
from nyx_ai_translator.providers.capabilities import provider_capabilities
from nyx_ai_translator.providers.routing import PROVIDER_ALIASES
from nyx_ai_translator.pipeline.profiles import profile_generation_enforced


Certification = Literal["tested", "compatibility-only", "not-tested", "partial", "blocked"]


@dataclass(frozen=True)
class ProviderRoute:
    slug: str
    value: str
    canonical: str
    category: str
    label: str
    certification: Certification
    certification_note: str
    setup_fields: tuple[str, ...] = ()

    def evidence(self) -> dict[str, Any]:
        limited = {"ai-openrouter": "2026-12-16", "free-auto": "2026-12-03"}.get(self.slug)
        matrix = self.certification_note == TESTED or self.slug in {"automatic", "ai-deepl"} or limited is not None
        return {
            "limited_check_date": limited,
            "historical": self.certification != "not-tested" or self.slug == "ai-deepl",
            "certification_version": "0.6.2" if matrix else None,
            "certification_date": "2026-07-15" if matrix else {
                "agent-assisted": "2026-07-24", "agent-claude": "2026-12-04",
            }.get(self.slug),
        }

    def public(self, cfg: dict[str, Any]) -> dict[str, Any]:
        from nyx_ai_translator import core

        provider = (cfg.get("providers") or {}).get(self.canonical, {})
        capabilities = provider_capabilities(self.canonical)
        return {
            **asdict(self),
            **self.evidence(),
            **credentials.endpoint_summary(cfg, self.canonical),
            "supports_name_instruction": profile_generation_enforced(self.canonical),
            "aliases": sorted(k for k, v in PROVIDER_ALIASES.items() if v == self.canonical),
            "readiness": core.provider_setup_status(self.canonical, cfg),
            "enabled": bool(
                provider.get(
                    "enabled",
                    self.canonical in {
                        "agent_assisted",
                        "free",
                        "google_free",
                        "mymemory",
                        "argos",
                    },
                )
            ),
            "configured_model": provider.get("model") or None,
            "recommended_model": core.RECOMMENDED_OPENROUTER_MODEL if self.canonical == "openrouter" else None,
            "has_api_key": bool(provider.get("api_key")),
            "credential_mode": provider.get("credential_mode") or "system",
            "credential_source": provider.get("credential_source") or "missing",
            "credential_vault": (
                "operating-system"
                if (provider.get("credential_mode") or "system") == "system"
                else provider.get("credential_mode") or "system"
            ),
            "has_endpoint": bool(provider.get("endpoint") or provider.get("base_url")),
            "capabilities": capabilities.as_dict(),
        }


TESTED = "Historical live test on v0.6.2 (2026-07-15). No current release certification."
NOT_TESTED = "Not tested by SubNyx because an API key or endpoint was unavailable. The route is retained but may fail."


PROVIDER_ROUTES: tuple[ProviderRoute, ...] = (
    ProviderRoute(
        "agent-assisted",
        "agent_assisted",
        "agent_assisted",
        "Agent subscription",
        "Agent-assisted (Codex/Hermes subscription)",
        "tested",
        "Real ten-cue SRT translations completed through both the durable machine "
        "CLI and Web GUI with a signed-in Codex agent on 2026-07-24. Requires an "
        "active authenticated agent after the job starts; SubNyx never reads or "
        "stores the agent's subscription sign-in details.",
    ),
    ProviderRoute(
        "agent-claude", "agent:claude", "agent_assisted", "Agent subscription",
        "Claude Code — agent-assisted (tested on Windows)", "tested",
        "Tested on Windows; other platforms not tested. Uses the same local batch exchange as Codex. "
        "Start the job, then paste its "
        "instruction into your signed-in Claude Code session. Live-tested on Windows with Claude Pro on 2026-12-04: external and embedded SRT, ASS, and PGS/OCR.",
    ),
    ProviderRoute(
        "free-auto", "free", "free", "Free online", "Automatic free fallback", "tested",
        "Historical v0.6.2 matrix (2026-07-15). The free route passed four ten-cue cases on 2026-12-03 "
        "(external and embedded SRT and ASS). Individual backends and platforms were not identified.",
    ),
    ProviderRoute("free-google", "google_free", "google_free", "Free online", "Google Translate — unofficial", "tested", TESTED),
    ProviderRoute("free-mymemory", "mymemory", "mymemory", "Free online", "MyMemory", "partial", "Windows: 7/10 inputs. Linux: two failed attempts, eight not run; anonymous access may throttle."),
    ProviderRoute("free-libretranslate", "free:libretranslate", "libretranslate", "Free online", "LibreTranslate public/server", "tested", TESTED, ("base_url", "api_key")),
    ProviderRoute(
        "ai-openrouter", "openrouter", "openrouter", "AI / premium", "OpenRouter", "tested",
        "Historical v0.6.2 matrix (2026-07-15). Limited OpenRouter checks with openai/gpt-6-luna included "
        "four ten-cue cases on 2026-12-03 (external and embedded SRT and ASS) and one ten-cue English-to-Arabic "
        "run on 2026-12-16 (AI glossary, translation and Best review). No current release certification.",
        ("api_key", "base_url", "model"),
    ),
    ProviderRoute("ai-openai", "openai", "openai", "AI / premium", "OpenAI", "tested", "Historical test against the official OpenAI API with gpt-4o-mini on Windows and Linux: ten small external, embedded, and OCR input variants. A subscription alone is not an API key.", ("api_key", "base_url", "model")),
    ProviderRoute("ai-gemini", "gemini", "gemini", "AI / premium", "Google Gemini", "tested", TESTED, ("api_key", "model")),
    ProviderRoute("ai-deepl", "deepl", "deepl", "AI / premium", "DeepL API", "not-tested",
                  "Per-cue translation was tested on 2026-07-15. Batched DeepL translation is live-unverified.",
                  ("api_key", "endpoint")),
    ProviderRoute("ai-google-cloud", "google_cloud", "google_cloud", "AI / premium", "Google Cloud Translation", "not-tested", NOT_TESTED, ("api_key",)),
    ProviderRoute("ai-azure", "azure", "azure", "AI / premium", "Microsoft Azure Translator", "blocked", "Historically tested; the latest audit could not authenticate. Verify your key, region and endpoint.", ("api_key", "endpoint", "region")),
    ProviderRoute("ai-custom-openai", "custom_openai", "custom_openai", "AI / premium", "Custom OpenAI-compatible API", "partial", "Local test server: 9/10 on Windows and 10/10 on Linux. Remote endpoints unverified.", ("api_key", "base_url", "model")),
    ProviderRoute(
        "local-ollama", "ollama", "ollama", "Local / offline", "Ollama", "partial",
        "Translation pipeline tested with qwen2.5:3b. 9/10 inputs passed on Windows and Linux; embedded ASS failed; "
        "that small model's Arabic output quality was unsuitable and QA flagged mixed-script text.",
        ("base_url", "model"),
    ),
    ProviderRoute("local-argos", "argos", "argos", "Local / offline", "Argos Translate", "tested", TESTED, ("base_url",)),
    ProviderRoute("local-libretranslate", "local:libretranslate", "libretranslate", "Local / offline", "LibreTranslate local server", "tested", TESTED, ("base_url", "api_key")),
    ProviderRoute("local-custom-openai", "local:openai-compatible", "custom_openai", "Local / offline", "Local OpenAI-compatible server", "partial", "Local test server: 10/10 on Windows and 9/10 on Linux. Embedded ASS returned invalid JSON on one run. Other endpoints unverified.", ("api_key", "base_url", "model")),
)

AUTOMATIC_ROUTE = ProviderRoute(
    "automatic", "auto", "auto", "Automatic", "Automatic — configured default only", "tested",
    "Historical test on v0.6.2 (2026-07-15). Automatic now uses the configured default only.",
)

def historical_status(name: str) -> str:
    name = PROVIDER_ALIASES.get(name, name)
    if name == "deepl":
        return "live-unverified"
    routes = [route for route in PROVIDER_ROUTES if route.canonical == name]
    if len(routes) != 1:
        return "not-recorded"
    status = routes[0].certification
    return status if status == "not-tested" else "historical-" + status
