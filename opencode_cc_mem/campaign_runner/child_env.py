"""Build child environments without handing out unrelated secrets.

The campaign runner starts three kinds of child processes:

* the shared OpenCode service and its client,
* gate commands,
* script stages.

Before this module every one of them inherited ``os.environ``, so a child saw
every provider key in the operator's shell.  This module gives each kind only
the variables it needs.

* ``opencode_env`` is an allowlist.  It keeps system paths, proxy settings,
  ``OPENCODE_*`` and ``MAGNOLIA_*`` variables, the provider keys and base URLs
  referenced by the OpenCode config (``{env:NAME}``), the keys of an explicitly
  named model, and the memory or critic key when that role is configured.
* ``script_env`` keeps the operator environment for project scripts, but drops
  anything that looks like a credential.

Both functions accept an explicit ``allow`` list of exact names.  Operators can
also set ``MAGNOLIA_CHILD_ENV_ALLOW`` (OpenCode) or
``MAGNOLIA_SCRIPT_ENV_ALLOW`` (scripts).
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

# Names that are credentials even when they do not match a suffix rule.
SECRET_NAMES = frozenset(
    {
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "OPENAI_API_KEY",
        "DEEPSEEK_API_KEY",
        "MISTRAL_API_KEY",
        "OPENROUTER_API_KEY",
        "GOOGLE_API_KEY",
        "GEMINI_API_KEY",
        "KIMI_API_KEY",
        "KIMI_PLAN_MAGNOLIA_API_KEY",
        "MOONSHOT_API_KEY",
        "ZAI_API_KEY",
        "ZHIPU_API_KEY",
        "OPENCODE_GO_API_KEY",
        "OPENCODE_API_KEY",
        "MAGNOLIA_LLM_API_KEY",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
        "GITHUB_TOKEN",
        "GH_TOKEN",
        "HF_TOKEN",
        "HUGGING_FACE_HUB_TOKEN",
        "WANDB_API_KEY",
        "OPENCODE_SERVER_PASSWORD",
        "OPENCODE_PASSWORD",
    }
)
SECRET_SUFFIXES = (
    "_API_KEY",
    "_AUTH_TOKEN",
    "_ACCESS_TOKEN",
    "_TOKEN",
    "_SECRET",
    "_SECRET_KEY",
    "_PASSWORD",
    "_PASSWD",
    "_PRIVATE_KEY",
    "_CREDENTIAL",
    "_CREDENTIALS",
)

SYSTEM_NAMES = frozenset(
    {
        "PATH",
        "HOME",
        "USER",
        "LOGNAME",
        "SHELL",
        "TMPDIR",
        "TMP",
        "TEMP",
        "LANG",
        "LANGUAGE",
        "TERM",
        "TZ",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "NO_PROXY",
        "ALL_PROXY",
        "http_proxy",
        "https_proxy",
        "no_proxy",
        "all_proxy",
        "NODE_EXTRA_CA_CERTS",
        "NODE_OPTIONS",
        "NODE_PATH",
        "NODE_ENV",
        "BUN_INSTALL",
        "PYTHONPATH",
        "PYTHONUTF8",
        "PYTHONIOENCODING",
        "PYTHONDONTWRITEBYTECODE",
        "VIRTUAL_ENV",
        "CONDA_PREFIX",
        "CONDA_DEFAULT_ENV",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "REQUESTS_CA_BUNDLE",
        "CURL_CA_BUNDLE",
    }
)
SYSTEM_PREFIXES = ("LC_",)
XDG_NAMES = frozenset(
    {
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_STATE_HOME",
        "XDG_CACHE_HOME",
        "XDG_RUNTIME_DIR",
    }
)
OPENCODE_PREFIX = "OPENCODE_"
MAGNOLIA_PREFIX = "MAGNOLIA_"

_ENV_REFERENCE = re.compile(r"\{env:([A-Za-z_][A-Za-z0-9_]*)\}")

# Provider -> (key names, base URL name).  This mirrors compchem_memory.llm:
# the memory client resolves a provider from the model name, and reads both the
# key and the optional base URL from the environment.
_PROVIDER_ENV: dict[str, tuple[tuple[str, ...], str | None]] = {
    "deepseek": (("DEEPSEEK_API_KEY",), "DEEPSEEK_BASE_URL"),
    "anthropic": (
        ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "MAGNOLIA_LLM_API_KEY"),
        "ANTHROPIC_BASE_URL",
    ),
    "openai": (("OPENAI_API_KEY",), "OPENAI_BASE_URL"),
    "kimi": (("KIMI_PLAN_MAGNOLIA_API_KEY", "KIMI_API_KEY"), "KIMI_BASE_URL"),
    "openrouter": (("OPENROUTER_API_KEY",), "OPENROUTER_BASE_URL"),
    "mistral": (("MISTRAL_API_KEY",), "MISTRAL_BASE_URL"),
    "zai": (("ZHIPU_API_KEY", "ZAI_API_KEY"), "ZAI_BASE_URL"),
    "opencode-go": (("OPENCODE_GO_API_KEY",), None),
    "opencode": (("OPENCODE_API_KEY", "OPENCODE_GO_API_KEY"), None),
    "google": (("GOOGLE_API_KEY", "GEMINI_API_KEY"), None),
}

# compchem_memory.llm model prefixes.  The slash form is checked first there:
# "vendor/model" is OpenRouter, except the OpenCode namespaces.
_MEMORY_MODEL_PREFIXES = (
    ("deepseek", "deepseek"),
    ("claude", "anthropic"),
    ("gpt-", "openai"),
    ("o1", "openai"),
    ("o3", "openai"),
    ("o4", "openai"),
    ("chatgpt", "openai"),
    ("kimi", "kimi"),
    ("k3", "kimi"),
    ("moonshot", "kimi"),
    ("mistral", "mistral"),
    ("ministral", "mistral"),
    ("magistral", "mistral"),
    ("devstral", "mistral"),
    ("codestral", "mistral"),
    ("pixtral", "mistral"),
    ("open-mistral", "mistral"),
    ("glm", "zai"),
)

# OpenCode model ids ("provider/model") to the provider that serves them.
_OPENCODE_PROVIDER_ALIASES = {
    "deepseek": "deepseek",
    "opencode-go": "opencode",
    "opencode": "opencode",
    "mistral": "mistral",
    "openai": "openai",
    "anthropic": "anthropic",
    "claude": "anthropic",
    "kimi-for-coding": "kimi",
    "kimi": "kimi",
    "zai-coding-plan": "zai",
    "zai": "zai",
    "glm": "zai",
    "openrouter": "openrouter",
    "google": "google",
    "gemini": "google",
}


def is_secret(name: str) -> bool:
    """Return True when a variable name looks like a credential."""
    upper = name.upper()
    return upper in SECRET_NAMES or upper.endswith(SECRET_SUFFIXES)


def memory_provider(model: str | None, explicit: str | None = None) -> str | None:
    """Return the provider compchem_memory.llm would use for ``model``."""
    if explicit:
        key = explicit.strip().lower()
        # A name the memory client accepts is honored as itself; only names it
        # does not know go through the OpenCode alias map (kimi-for-coding).
        if key not in _PROVIDER_ENV:
            key = _OPENCODE_PROVIDER_ALIASES.get(key, key)
        if key in _PROVIDER_ENV:
            return key
    if not model:
        return None
    lowered = model.strip().lower()
    # The Go plan is its own memory provider (HTTP endpoint, bare model id).
    # Check it before the CLI namespace: compchem_memory.llm does the same.
    if lowered.startswith("opencode-go/"):
        return "opencode-go"
    if lowered.startswith("opencode/"):
        return "opencode"
    if "/" in lowered:
        return "openrouter"
    for prefix, provider in _MEMORY_MODEL_PREFIXES:
        if lowered.startswith(prefix):
            return provider
    return None


def opencode_provider(model: str | None) -> str | None:
    """Return the provider of an OpenCode model id (``provider/model``)."""
    if not model or "/" not in model:
        return None
    return _OPENCODE_PROVIDER_ALIASES.get(model.split("/", 1)[0].strip().lower())


def provider_key_names(provider: str | None) -> tuple[str, ...]:
    """Return the environment names that hold a provider's key and base URL."""
    if not provider:
        return ()
    keys, base = _PROVIDER_ENV.get(provider, ((), None))
    return (*keys, *((base,) if base else ()))


def provider_key_name(model: str | None) -> str | None:
    """Return the first key name of an OpenCode model's provider."""
    names = provider_key_names(opencode_provider(model))
    return names[0] if names else None


def _explicit_allow(source: Mapping[str, str], name: str) -> set[str]:
    raw = source.get(name, "")
    return {part.strip() for part in raw.split(",") if part.strip()}


def _allowed_base_names(source: Mapping[str, str], extra: Iterable[str]) -> set[str]:
    names = set(SYSTEM_NAMES) | set(XDG_NAMES) | set(extra)
    for name in source:
        if name.startswith(SYSTEM_PREFIXES):
            names.add(name)
        elif name.startswith(OPENCODE_PREFIX) or name.startswith(MAGNOLIA_PREFIX):
            names.add(name)
    return names


def _config_text(config: Any) -> str:
    if config is None:
        return ""
    if isinstance(config, str):
        return config
    try:
        return json.dumps(config, sort_keys=True)
    except (TypeError, ValueError):
        return ""


def _configs(config: Any, configs: Iterable[Any]) -> tuple[Any, ...]:
    values = list(configs)
    if config is not None:
        values.insert(0, config)
    return tuple(values)


def _as_json(config: Any) -> Any:
    if isinstance(config, str):
        try:
            return json.loads(config)
        except json.JSONDecodeError:
            return {}
    return config


def _walk_values(value: Any, key: str) -> list[Any]:
    """Return every value stored under ``key`` anywhere in a JSON value."""
    found: list[Any] = []
    if isinstance(value, Mapping):
        for name, item in value.items():
            if name == key:
                found.append(item)
            found.extend(_walk_values(item, key))
    elif isinstance(value, list):
        for item in value:
            found.extend(_walk_values(item, key))
    return found


def _mentions_mcp(config: Any) -> bool:
    parsed = _as_json(config)
    return isinstance(parsed, Mapping) and "mcp" in parsed


def _mentions_memory_mcp(config: Any) -> bool:
    return "compchem-memory" in _config_text(config)


def _memory_key_names(
    configs: Sequence[Any], base: Mapping[str, str]
) -> set[str]:
    """Return the key and base URL names the memory MCP may need."""
    models: list[str] = []
    providers: list[str] = []
    legacy_models: list[str] = []
    legacy_providers: list[str] = []
    for config in configs:
        parsed = _as_json(config)
        models.extend(str(item) for item in _walk_values(parsed, "MAGNOLIA_MEMORY_MODEL"))
        providers.extend(
            str(item) for item in _walk_values(parsed, "MAGNOLIA_MEMORY_PROVIDER")
        )
        legacy_models.extend(str(item) for item in _walk_values(parsed, "MAGNOLIA_LLM_MODEL"))
        legacy_providers.extend(
            str(item) for item in _walk_values(parsed, "MAGNOLIA_LLM_PROVIDER")
        )
    if not models and base.get("MAGNOLIA_MEMORY_MODEL"):
        models = [base["MAGNOLIA_MEMORY_MODEL"]]
    if not providers and base.get("MAGNOLIA_MEMORY_PROVIDER"):
        providers = [base["MAGNOLIA_MEMORY_PROVIDER"]]
    if not models and base.get("MAGNOLIA_LLM_MODEL"):
        legacy_models = [base["MAGNOLIA_LLM_MODEL"]]
    if not providers and base.get("MAGNOLIA_LLM_PROVIDER"):
        legacy_providers = [base["MAGNOLIA_LLM_PROVIDER"]]
    if not models:
        models = legacy_models
    if not providers:
        providers = legacy_providers
    explicit = providers[0] if providers else None
    names: set[str] = set()
    for model in models:
        names.update(provider_key_names(memory_provider(model, explicit)))
    if not models and providers:
        # The operator set only a provider; llm.py then uses its default model.
        for provider in providers:
            names.update(provider_key_names(memory_provider(None, provider)))
    if (models or providers) and not names:
        # Unknown memory model or provider: keep the documented default key.
        names.update(provider_key_names("deepseek"))
    if not models and not providers:
        # No memory model is configured anywhere.  If a config explicitly
        # lists MCP servers and none is compchem-memory, keep no memory key.
        if configs and any(_mentions_mcp(config) for config in configs):
            if not any(_mentions_memory_mcp(config) for config in configs):
                return set()
        names.update(provider_key_names("deepseek"))
    return names


def _enabled(value: str | None) -> bool:
    return bool(value) and value.strip().lower() not in {"0", "false", "no", "off"}


def _critic_key_names(base: Mapping[str, str]) -> set[str]:
    """Return the key of the optional claim critic, when it is enabled."""
    if not _enabled(base.get("MAGNOLIA_CRITIC")):
        return set()
    if base.get("MAGNOLIA_CRITIC_API_KEY"):
        return {"MAGNOLIA_CRITIC_API_KEY"}
    model = base.get("MAGNOLIA_CRITIC_MODEL")
    provider = base.get("MAGNOLIA_CRITIC_PROVIDER")
    return set(provider_key_names(memory_provider(model, provider)))


def _model_key_names(models: Iterable[str]) -> set[str]:
    names: set[str] = set()
    for model in models:
        names.update(provider_key_names(opencode_provider(model)))
    return names


def opencode_env(
    base: Mapping[str, str] | None = None,
    *,
    config: Any = None,
    configs: Iterable[Any] = (),
    models: Iterable[str] = (),
    allow: Iterable[str] = (),
    include_memory_key: bool = True,
) -> dict[str, str]:
    """Return the environment for an OpenCode server or client process.

    ``config`` and ``configs`` are OpenCode configurations (dicts or their JSON
    text).  Every ``{env:NAME}`` reference in them is kept, because the
    provider needs it.  ``models`` names OpenCode model ids whose provider keys
    must survive.  ``allow`` lists exact environment names.
    """
    source = os.environ if base is None else base
    all_configs = _configs(config, configs)
    referenced = {
        name
        for config_item in all_configs
        for name in _ENV_REFERENCE.findall(_config_text(config_item))
    }
    keep = set(allow) | _explicit_allow(source, "MAGNOLIA_CHILD_ENV_ALLOW") | referenced
    keep |= _model_key_names(models)
    if include_memory_key:
        keep |= _memory_key_names(all_configs, source)
    keep |= _critic_key_names(source)
    names = _allowed_base_names(source, keep)
    return {
        name: source[name]
        for name in names
        if name in source and (not is_secret(name) or name in keep)
    }


def script_env(
    base: Mapping[str, str] | None = None,
    *,
    allow: Iterable[str] = (),
) -> dict[str, str]:
    """Return the environment for a project gate or script stage.

    Project scripts may need the operator environment, so this is a deny-list:
    everything is kept except credentials, and ``allow`` is re-added.  The
    OpenCode override is deliberately not inherited here.
    """
    source = os.environ if base is None else base
    permitted = set(allow) | _explicit_allow(source, "MAGNOLIA_SCRIPT_ENV_ALLOW")
    return {
        name: value
        for name, value in source.items()
        if name in permitted or not is_secret(name)
    }
