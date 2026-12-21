"""Provider credential storage without plaintext configuration by default."""

from __future__ import annotations

import copy
import os
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import urlsplit


SERVICE_NAME = "Nyx-AI-Translator"
CREDENTIAL_MODES = {"system", "session", "environment", "plaintext"}
_SESSION_CREDENTIALS: dict[str, str] = {}


class CredentialStoreError(RuntimeError):
    """Raised when an OS credential operation cannot be completed safely."""


class EndpointConsentRequired(ValueError):
    """Changing this endpoint requires permission to reuse an existing key."""


class CredentialStore(Protocol):
    def available(self) -> bool: ...
    def get(self, provider: str) -> str: ...
    def set(self, provider: str, secret: str) -> None: ...
    def delete(self, provider: str) -> None: ...


@dataclass
class SystemCredentialStore:
    """Thin, mockable wrapper around the operating-system keyring."""

    service_name: str = SERVICE_NAME

    @staticmethod
    def _account(provider: str) -> str:
        return f"provider:{provider}:api-key"

    def _keyring(self) -> Any:
        try:
            import keyring
            from keyring.backends.fail import Keyring as FailKeyring
        except ImportError as exc:  # pragma: no cover - dependency/packaging failure
            raise CredentialStoreError(
                "The system credential helper is unavailable. Repair SubNyx or use "
                "an environment variable/session-only credential."
            ) from exc
        backend = keyring.get_keyring()
        if isinstance(backend, FailKeyring) or float(getattr(backend, "priority", 0)) <= 0:
            raise CredentialStoreError(
                "No usable operating-system credential vault is available. "
                "Use an environment variable, session-only storage, or explicitly "
                "choose plaintext compatibility mode."
            )
        return keyring

    def available(self) -> bool:
        try:
            self._keyring()
            return True
        except CredentialStoreError:
            return False

    def get(self, provider: str) -> str:
        try:
            value = self._keyring().get_password(
                self.service_name, self._account(provider)
            )
            return str(value or "")
        except CredentialStoreError:
            raise
        except Exception as exc:  # keyring backends use platform-specific errors
            raise CredentialStoreError(
                f"Could not read the {provider} credential from the system vault."
            ) from exc

    def set(self, provider: str, secret: str) -> None:
        if not secret:
            raise ValueError("credential cannot be empty")
        try:
            keyring = self._keyring()
            keyring.set_password(
                self.service_name, self._account(provider), secret
            )
            if keyring.get_password(
                self.service_name, self._account(provider)
            ) != secret:
                raise CredentialStoreError(
                    f"The {provider} credential could not be verified after storage."
                )
        except CredentialStoreError:
            raise
        except Exception as exc:
            raise CredentialStoreError(
                f"Could not store the {provider} credential in the system vault."
            ) from exc

    def delete(self, provider: str) -> None:
        try:
            keyring = self._keyring()
            try:
                keyring.delete_password(
                    self.service_name, self._account(provider)
                )
            except keyring.errors.PasswordDeleteError:
                return
        except CredentialStoreError:
            raise
        except Exception as exc:
            raise CredentialStoreError(
                f"Could not delete the {provider} credential from the system vault."
            ) from exc


def default_store() -> CredentialStore:
    return SystemCredentialStore()


def credential_mode(provider: dict[str, Any]) -> str:
    value = str(provider.get("credential_mode") or "system").casefold()
    return value if value in CREDENTIAL_MODES else "system"


def session_credential(provider: str) -> str:
    return _SESSION_CREDENTIALS.get(provider, "")


def set_session_credential(provider: str, secret: str) -> None:
    if secret:
        _SESSION_CREDENTIALS[provider] = secret
    else:
        _SESSION_CREDENTIALS.pop(provider, None)


def hydrate_credentials(
    cfg: dict[str, Any],
    *,
    store: CredentialStore | None = None,
) -> list[str]:
    """Hydrate runtime-only API keys and return bounded readiness warnings."""
    store = store or default_store()
    warnings: list[str] = []
    for name, raw in (cfg.get("providers") or {}).items():
        if not isinstance(raw, dict) or "api_key" not in raw:
            continue
        mode = credential_mode(raw)
        raw["credential_mode"] = mode
        if raw.get("api_key"):
            raw["credential_source"] = (
                "plaintext-compatibility" if mode == "plaintext" else "legacy-plaintext"
            )
            continue
        if mode == "system":
            try:
                raw["api_key"] = store.get(str(name))
                raw["credential_source"] = "system-vault" if raw["api_key"] else "missing"
                if not raw["api_key"] and raw.get("api_key_present"):
                    raw["api_key_present"] = False
            except CredentialStoreError as exc:
                # A keyless installation with no backend has nothing to redirect.
                # A known vault key or a failed read from a usable vault is different.
                raw["credential_source"] = (
                    "vault-unavailable" if raw.get("api_key_present") or store.available() else "missing"
                )
                if raw.get("api_key_present"):
                    warnings.append(str(exc))
        elif mode == "session":
            raw["api_key"] = session_credential(str(name))
            raw["credential_source"] = "session" if raw["api_key"] else "missing"
        elif mode == "environment":
            raw["credential_source"] = "environment"
        else:
            raw["credential_source"] = "plaintext-compatibility"
    return warnings


PROVIDER_ENV = {
    "OPENROUTER_API_KEY": ("openrouter", "api_key"),
    "OPENROUTER_MODEL": ("openrouter", "model"),
    "OPENAI_API_KEY": ("openai", "api_key"),
    "OPENAI_MODEL": ("openai", "model"),
    "GEMINI_API_KEY": ("gemini", "api_key"),
    "GEMINI_MODEL": ("gemini", "model"),
    "DEEPL_API_KEY": ("deepl", "api_key"),
    "GOOGLE_TRANSLATE_API_KEY": ("google_cloud", "api_key"),
    "AZURE_TRANSLATOR_KEY": ("azure", "api_key"),
    "AZURE_TRANSLATOR_ENDPOINT": ("azure", "endpoint"),
    "AZURE_TRANSLATOR_REGION": ("azure", "region"),
    "LIBRETRANSLATE_API_KEY": ("libretranslate", "api_key"),
    "LIBRETRANSLATE_URL": ("libretranslate", "base_url"),
    "ARGOS_URL": ("argos", "base_url"),
    "OLLAMA_BASE_URL": ("ollama", "base_url"),
    "OLLAMA_MODEL": ("ollama", "model"),
}


def apply_env_overrides(cfg: dict[str, Any]) -> None:
    """Keep temporary settings reversible across edits and deep copies."""
    from nyx_ai_translator.providers.routing import invalid_provider_field, normalize_provider_alias

    def override(section: str, field: str, value: Any, provider: str = "") -> None:
        target = cfg[section]
        if provider:
            target = target[provider]
        original = {field: target[field]} if field in target else {}
        if field == "api_key":
            # Do not retain a second vault/session key or the environment key in metadata.
            source = target.get("credential_source")
            if source in {"system-vault", "session"}:
                original = {"api_key": "", "api_key_present": True}
            if source:
                original["credential_source"] = source
            target["credential_source"] = "environment"
        history = cfg.setdefault("_runtime", {}).setdefault("environment_overrides", [])
        history.append((section, provider, field, original, None if field == "api_key" else value))
        target[field] = value

    for variable, (name, key) in PROVIDER_ENV.items():
        if os.environ.get(variable):
            override("providers", key, os.environ[variable], name)
            if not invalid_provider_field(name, cfg):
                override("providers", "enabled", True, name)
    if os.environ.get("NYX_TRANSLATOR_PROVIDER"):
        override("general", "default_provider", normalize_provider_alias(os.environ["NYX_TRANSLATOR_PROVIDER"]))
    if os.environ.get("NYX_TRANSLATOR_MODEL"):
        name = normalize_provider_alias(cfg["general"].get("default_provider", "openrouter"))
        if name in cfg["providers"]:
            override("providers", "model", os.environ["NYX_TRANSLATOR_MODEL"], name)
    for key in ("engine", "language", "components_dir"):
        if value := os.environ.get("NYX_OCR_" + key.upper()):
            override("ocr", key, value)


def saved_settings(cfg: dict[str, Any]) -> dict[str, Any]:
    """Undo unchanged overlays in reverse order (a model can be overridden twice)."""
    result = copy.deepcopy({key: value for key, value in cfg.items() if key != "_runtime"})
    history = (cfg.get("_runtime") or {}).get("environment_overrides", [])
    for section, name, field, original, applied in reversed(history):
        target = result[section][name] if name else result[section]
        if field == "api_key":
            if target.get("credential_source") != "environment":
                continue
            target.pop("credential_source", None)
        elif target.get(field) != applied:
            continue
        target.pop(field, None)
        target.update(original)
    return result


def _same_endpoint(saved: Any, imported: Any) -> bool:
    """Compare spelling only. Never use a normalized URL for dispatch."""
    if not isinstance(saved, str) or not isinstance(imported, str):
        return False
    try:
        left, right = urlsplit(saved), urlsplit(imported)
    except ValueError:
        return False
    return (
        left.scheme == right.scheme and left.scheme in {"http", "https"}
        and bool(left.netloc) and left.username is None and right.username is None
        and left.netloc.lower() == right.netloc.lower()
        and left.path.rstrip("/") == right.path.rstrip("/")
        and left.query == right.query and left.fragment == right.fragment
    )


def endpoint_change_requires_consent(cfg: dict[str, Any], name: str, changes: dict[str, Any]) -> bool:
    """Compare with the saved address even when this process overrides it."""
    current = cfg["providers"].get(name, {})
    saved = saved_settings(cfg)["providers"].get(name, {})
    changed = False
    for field in ("base_url", "endpoint"):
        if field not in changes:
            continue
        if changes[field] == saved.get(field) or _same_endpoint(saved.get(field), changes[field]):
            # Preserve exact spelling, including significant trailing slashes.
            changes.pop(field)
        else:
            changed = True
    if not changed or "api_key" not in current:
        return False
    if (current.get("api_key") or current.get("api_key_present") or current.get("credential_ref")
            or current.get("credential_source") == "vault-unavailable" or session_credential(name)):
        return True
    # Raw settings and other modes may hide a dormant vault key.
    if credential_mode(current) != "system" or not current.get("credential_source"):
        try:
            store = default_store()
            return store.available() and bool(store.get(name))
        except CredentialStoreError:
            return True
    return False


def validate_import_endpoints(cfg: dict[str, Any], providers: Any) -> None:
    """An import cannot authorize sending an existing key to a new address."""
    if not isinstance(providers, dict):
        raise ValueError("expected provider settings")
    for name, changes in providers.items():
        if not isinstance(changes, dict):
            raise ValueError("expected provider settings")
        if endpoint_change_requires_consent(cfg, name, changes):
            raise ValueError(f"Cannot import a changed {name} endpoint with an existing credential")


def authorize_endpoint(cfg: dict[str, Any], name: str, changes: dict[str, Any]) -> None:
    current = cfg["providers"][name]
    replacement = changes.get("api_key")
    replacing = bool(replacement and replacement != current.get("api_key"))
    protected = endpoint_change_requires_consent(cfg, name, changes)
    mode = changes.get("credential_mode", credential_mode(current))
    if replacing and mode == "environment":
        raise ValueError("Environment credentials must be set in the process environment.")
    if protected and not changes.get("confirm_endpoint_change"):
        if current.get("credential_source") == "environment" or not (replacing or changes.get("clear_api_key")):
            raise EndpointConsentRequired("Confirm the endpoint change before using an existing credential there.")
        if replacing:
            # A new session/plaintext key must not leave a dormant vault key
            # available for the new destination, or vice versa.
            if mode != "system":
                clear_credential(cfg, name)
            else:
                set_session_credential(name, "")
    if replacing or protected:
        cfg.setdefault("_runtime", {})["refresh_config_backup"] = True


def endpoint_summary(cfg: dict[str, Any], name: str) -> dict[str, str]:
    provider = (cfg.get("providers") or {}).get(name, {})
    field = "endpoint" if "endpoint" in provider else "base_url"
    address = provider.get(field)
    if not address:
        return {}
    try:
        parsed = urlsplit(address)
        if not parsed.hostname or parsed.scheme not in {"http", "https"}:
            return {}
        origin = parsed.scheme + "://" + parsed.netloc.rsplit("@", 1)[-1]
    except (TypeError, ValueError):
        return {}
    temporary = any(p == name and f == field and applied == address
                    for _, p, f, _, applied in cfg.get("_runtime", {}).get("environment_overrides", []))
    return {"endpoint_origin": origin, "endpoint_source": "environment" if temporary else "settings"}


def prepare_for_persistence(
    cfg: dict[str, Any],
    *,
    store: CredentialStore | None = None,
) -> dict[str, Any]:
    """Return a persistence-safe copy, storing secrets according to their mode."""
    store = store or default_store()
    persisted = saved_settings(cfg)
    providers = persisted.get("providers")
    if not isinstance(providers, dict):
        return persisted  # Recovery preserves a damaged section for settings validation.
    for name, provider in providers.items():
        if not isinstance(provider, dict) or "api_key" not in provider:
            continue
        secret = str(provider.get("api_key") or "")
        mode = credential_mode(provider)
        provider["credential_mode"] = mode
        source = provider.pop("credential_source", None)
        if source == "environment":
            secret = ""
        if mode == "system" and secret and source != "system-vault":
            store.set(str(name), secret)
        elif mode == "session" and secret and source != "session":
            set_session_credential(str(name), secret)
        provider["api_key"] = secret if mode == "plaintext" else ""
        preserve_presence = mode == "system" or (mode == "session" and source == "session")
        provider["api_key_present"] = bool(secret or (preserve_presence and provider.get("api_key_present")))
    return persisted


def migrate_plaintext_credentials(
    cfg: dict[str, Any],
    saved: dict[str, Any],
    *,
    store: CredentialStore | None = None,
) -> tuple[dict[str, Any], tuple[str, ...]]:
    """Migrate legacy plaintext keys only after a verified vault write."""
    store = store or default_store()
    migrated = copy.deepcopy(saved)
    names: list[str] = []
    providers = saved.get("providers")
    if not isinstance(providers, dict):
        return migrated, ()
    for name, saved_provider in providers.items():
        if not isinstance(saved_provider, dict):
            continue
        secret = str(saved_provider.get("api_key") or "")
        explicit_mode = saved_provider.get("credential_mode")
        if not secret or explicit_mode in {"plaintext", "session", "environment"}:
            continue
        store.set(str(name), secret)
        if store.get(str(name)) != secret:
            raise CredentialStoreError(
                f"The {name} credential migration could not be verified."
            )
        target = migrated.setdefault("providers", {}).setdefault(name, {})
        target["api_key"] = ""
        target["api_key_present"] = True
        target["credential_mode"] = "system"
        runtime = (cfg.get("providers") or {}).get(name)
        if isinstance(runtime, dict):
            runtime["credential_mode"] = "system"
            runtime["credential_source"] = "system-vault"
        names.append(str(name))
    return migrated, tuple(names)


def clear_credential(
    cfg: dict[str, Any],
    provider: str,
    *,
    store: CredentialStore | None = None,
) -> None:
    store = store or default_store()
    target = (cfg.get("providers") or {}).get(provider)
    if not isinstance(target, dict):
        return
    if store.available():
        store.delete(provider)
        if store.get(provider):
            raise CredentialStoreError(f"Could not verify removal of the {provider} credential from the system vault.")
    elif credential_mode(target) == "system" and (
        target.get("api_key_present") or target.get("credential_source") == "system-vault"
    ):
        raise CredentialStoreError(f"Reconnect the system vault to remove the saved {provider} credential.")
    set_session_credential(provider, "")
    cfg.setdefault("_runtime", {})["refresh_config_backup"] = True
    target["api_key"] = ""
    target["api_key_present"] = False
    target["credential_source"] = "missing"


def environment_credential_present(provider: str) -> bool:
    names = {
        "openrouter": "OPENROUTER_API_KEY",
        "openai": "OPENAI_API_KEY",
        "gemini": "GEMINI_API_KEY",
        "deepl": "DEEPL_API_KEY",
        "google_cloud": "GOOGLE_TRANSLATE_API_KEY",
        "azure": "AZURE_TRANSLATOR_KEY",
        "libretranslate": "LIBRETRANSLATE_API_KEY",
        "custom_openai": "CUSTOM_OPENAI_API_KEY",
    }
    variable = names.get(provider)
    return bool(variable and os.environ.get(variable))
