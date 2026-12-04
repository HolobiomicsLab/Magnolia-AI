"""Build child environments without handing out unrelated secrets.

The campaign runner starts three kinds of child processes:

* the shared OpenCode service and its client,
* gate commands,
* script stages.

Before this module every one of them inherited ``os.environ``, so a child saw
every provider key in the operator's shell.  This module gives each kind only
the variables it needs.

* ``opencode_env`` is an allowlist.  It keeps system paths, proxy settings,
  ``OPENCODE_*`` and ``MAGNOLIA_*`` variables, the provider keys referenced by
  the OpenCode config (``{env:NAME}``), the key of an explicitly named model,
  and the memory model's key.  Nothing else is passed.
* ``script_env`` keeps the operator environment for project scripts, but drops
  anything that looks like a credential.

Both functions accept an explicit ``allow`` list.  Operators can also set
``MAGNOLIA_CHILD_ENV_ALLOW`` to a comma-separated list of extra names.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterable, Mapping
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
        "MOONSHOT_API_KEY",
        "ZAI_API_KEY",
        "OPENCODE_GO_API_KEY",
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
    "_SECRET",
    "_PASSWORD",
    "_PRIVATE_KEY",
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

# Provider prefix (before "/") or model prefix to the environment variable the
# memory client reads.  Keep this in step with compchem_memory.llm.
_PROVIDER_KEYS = (
    ("opencode-go", ("OPENCODE_GO_API_KEY",)),
    ("deepseek", ("DEEPSEEK_API_KEY",)),
    ("anthropic", ("ANTHROPIC_API_KEY",)),
    ("claude", ("ANTHROPIC_API_KEY",)),
    ("openai", ("OPENAI_API_KEY",)),
    ("gpt", ("OPENAI_API_KEY",)),
    ("o1", ("OPENAI_API_KEY",)),
    ("o3", ("OPENAI_API_KEY",)),
    ("o4", ("OPENAI_API_KEY",)),
    ("chatgpt", ("OPENAI_API_KEY",)),
    ("kimi", ("KIMI_API_KEY",)),
    ("k3", ("KIMI_API_KEY",)),
    ("moonshot", ("KIMI_API_KEY",)),
    ("mistral", ("MISTRAL_API_KEY",)),
    ("openrouter", ("OPENROUTER_API_KEY",)),
    ("glm", ("ZHIPU_API_KEY", "ZAI_API_KEY")),
    ("zai", ("ZHIPU_API_KEY", "ZAI_API_KEY")),
    ("zhipu", ("ZHIPU_API_KEY", "ZAI_API_KEY")),
)


def is_secret(name: str) -> bool:
    """Return True when a variable name looks like a credential."""
    return name in SECRET_NAMES or name.endswith(SECRET_SUFFIXES)


def provider_key_names(model: str | None) -> tuple[str, ...]:
    """Return the environment variables that may hold a model's provider key."""
    if not model:
        return ()
    lowered = model.strip().lower()
    for prefix, env_names in _PROVIDER_KEYS:
        if lowered.startswith(prefix):
            return env_names
    return ()


def provider_key_name(model: str | None) -> str | None:
    """Return the first environment variable that may hold a model's key."""
    names = provider_key_names(model)
    return names[0] if names else None


def _explicit_allow() -> set[str]:
    raw = os.environ.get("MAGNOLIA_CHILD_ENV_ALLOW", "")
    return {part.strip() for part in raw.split(",") if part.strip()}


def _allowed_base_names(extra: Iterable[str]) -> set[str]:
    names = set(SYSTEM_NAMES) | set(XDG_NAMES) | set(extra) | _explicit_allow()
    for name in os.environ:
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


def _as_json(config: Any) -> Any:
    """Return parsed JSON when ``config`` is text; otherwise the value as is."""
    if isinstance(config, str):
        try:
            return json.loads(config)
        except json.JSONDecodeError:
            return {}
    return config


def _memory_key_names(config: Any, base: Mapping[str, str]) -> set[str]:
    """Return the provider key (or keys) the memory MCP may need."""
    config = _as_json(config)
    models = [str(item) for item in _walk_values(config, "MAGNOLIA_MEMORY_MODEL")]
    providers = [str(item) for item in _walk_values(config, "MAGNOLIA_MEMORY_PROVIDER")]
    if not models and base.get("MAGNOLIA_MEMORY_MODEL"):
        models = [base["MAGNOLIA_MEMORY_MODEL"]]
    if not providers and base.get("MAGNOLIA_MEMORY_PROVIDER"):
        providers = [base["MAGNOLIA_MEMORY_PROVIDER"]]
    names: set[str] = set()
    for value in (*models, *providers):
        names.update(provider_key_names(value))
    if models and not names:
        # Unknown memory model: keep the documented default provider key.
        names.add("DEEPSEEK_API_KEY")
    if not models and not providers:
        # No memory model is configured.  Keep the documented default so an
        # inherited config that enables the memory MCP still works.
        names.add("DEEPSEEK_API_KEY")
    return names


def _enabled(value: str | None) -> bool:
    return bool(value) and value.strip().lower() not in {"0", "false", "no", "off"}


def _critic_key_names(base: Mapping[str, str]) -> set[str]:
    """Return the key of the optional claim critic, when it is enabled."""
    if not _enabled(base.get("MAGNOLIA_CRITIC")):
        return set()
    if base.get("MAGNOLIA_CRITIC_API_KEY"):
        return {"MAGNOLIA_CRITIC_API_KEY"}
    model = base.get("MAGNOLIA_CRITIC_MODEL") or base.get("MAGNOLIA_CRITIC_PROVIDER")
    return set(provider_key_names(model))


def opencode_env(
    base: Mapping[str, str] | None = None,
    *,
    config: Any = None,
    allow: Iterable[str] = (),
    include_memory_key: bool = True,
) -> dict[str, str]:
    """Return the environment for an OpenCode server or client process.

    ``config`` is the OpenCode configuration (a dict or its JSON text).  Every
    ``{env:NAME}`` reference in it is kept, because the provider needs it.
    ``allow`` names a model (or environment names) whose provider key must
    survive, for callers that know the route.
    """
    source = os.environ if base is None else base
    config_text = _config_text(config)
    referenced = set(_ENV_REFERENCE.findall(config_text))
    memory = _memory_key_names(config, source) if include_memory_key else set()
    memory |= _critic_key_names(source)
    permitted = set(_explicit_allow())
    for item in allow:
        keys = provider_key_names(item)
        permitted.update(keys if keys else (item,))
    names = _allowed_base_names(permitted) | referenced | memory
    keep_secrets = permitted | referenced | memory
    return {
        name: source[name]
        for name in names
        if name in source and (not is_secret(name) or name in keep_secrets)
    }


def script_env(
    base: Mapping[str, str] | None = None,
    *,
    allow: Iterable[str] = (),
) -> dict[str, str]:
    """Return the environment for a project gate or script stage.

    Project scripts may need the operator environment, so this is a deny-list:
    everything is kept except credentials, and ``allow`` is re-added.
    """
    source = os.environ if base is None else base
    permitted = set(allow) | _explicit_allow()
    return {
        name: value
        for name, value in source.items()
        if name in permitted or not is_secret(name)
    }
