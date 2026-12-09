"""Derive the memory model from the main model.

The user makes one model decision. This module turns that choice into the
(memory model, explicit provider) pair the memory client can actually route:

- a direct provider gets a bare model id (``claude-haiku-4-5``), because the
  memory client routes any unresolved ``vendor/model`` to OpenRouter;
- ``opencode-go`` and ``opencode`` keep their prefix;
- OpenRouter gets ``vendor/model`` with no ``openrouter/`` prefix;
- a provider the memory client does not know is routed through the OpenCode
  CLI (``provider="opencode"``), which can run models OpenCode is signed in to.

The caller verifies the choice with one real call before enabling memory.
Nothing here decides whether a call works.
"""

from __future__ import annotations

from dataclasses import dataclass

# Matched on the model id AFTER the provider prefix, so a provider named
# ``minimax`` does not look like a ``mini`` model.
CHEAP_KEYWORDS = ("flash", "mini", "haiku", "free", "nano", "lite")

# OpenCode provider ids that the memory client knows by another name.
PROVIDER_ALIASES: dict[str, str] = {
    "zai-coding-plan": "zai",
    "kimi-for-coding": "kimi",
    "claude": "anthropic",
}

# Providers the memory client sends straight to the vendor API.
DIRECT_PROVIDERS = frozenset({"deepseek", "anthropic", "openai", "kimi", "mistral", "zai"})

# Cheap memory model per memory-client provider, in the form the client routes
# correctly (bare for direct providers, prefixed for OpenCode, vendor/model for
# OpenRouter). Values match compchem_memory.llm._DEFAULT_MODEL where one exists.
CHEAP_BY_PROVIDER: dict[str, str] = {
    "deepseek": "deepseek-flash",
    "anthropic": "claude-haiku-4-5-20251001",
    "openai": "gpt-4o-mini",
    "kimi": "k3",
    "openrouter": "deepseek/deepseek-v4.1-flash",
    "mistral": "mistral-small-latest",
    "zai": "glm-5.3-flash",
    "opencode-go": "opencode-go/deepseek-v4.1-flash",
    "opencode": "opencode/deepseek-v4.1-flash-free",
}

# Bare model ids the memory client infers a provider from (llm.py prefix table).
BARE_PREFIXES: tuple[tuple[str, str], ...] = (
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


@dataclass(frozen=True)
class MemoryChoice:
    """A memory model plus the provider the installer must pin, if any."""

    model: str
    provider: str = ""


def provider_of(model: str) -> str:
    """Provider id of ``provider/model``; empty when the id has no prefix."""
    text = (model or "").strip()
    if "/" not in text:
        return ""
    return text.split("/", 1)[0].strip().lower()


def model_id(model: str) -> str:
    """The part after the provider prefix, lower-cased."""
    text = (model or "").strip()
    if "/" not in text:
        return text.lower()
    return text.split("/", 1)[1].strip().lower()


def provider_key(model: str) -> str:
    """The memory-client provider for ``model``, aliases resolved."""
    provider = provider_of(model)
    if provider:
        return PROVIDER_ALIASES.get(provider, provider)
    lowered = (model or "").strip().lower()
    for prefix, name in BARE_PREFIXES:
        if lowered.startswith(prefix):
            return name
    return ""


def is_cheap(model: str) -> bool:
    """True when the model id looks like a cheap class."""
    mid = model_id(model)
    return any(word in mid for word in CHEAP_KEYWORDS)


def _normalized(provider: str, mid: str) -> str:
    """The model string the memory client routes to ``provider``."""
    if provider in ("opencode-go", "opencode"):
        return f"{provider}/{mid}"
    if provider == "openrouter":
        return mid  # vendor/model; a leading openrouter/ would misroute
    if provider in DIRECT_PROVIDERS:
        return mid  # bare id; a vendor/ prefix would misroute to OpenRouter
    return ""


def derive_memory_choice(main_model: str) -> MemoryChoice:
    """The memory model to try for ``main_model``.

    A cheap main model is reused in the client's routing form. Otherwise the
    same provider's cheap model is used. A provider the client does not know
    goes through the OpenCode CLI, which can run what OpenCode is signed in to.
    """
    main = (main_model or "").strip()
    if not main:
        return MemoryChoice("", "")
    provider = provider_key(main)
    mid = model_id(main)
    if is_cheap(main):
        normalized = _normalized(provider, mid)
        if normalized:
            return MemoryChoice(normalized, "")
        return MemoryChoice(main, "opencode")
    if provider in CHEAP_BY_PROVIDER:
        return MemoryChoice(CHEAP_BY_PROVIDER[provider], "")
    return MemoryChoice(main, "opencode")


def derive_memory_model(main_model: str) -> str:
    """Compatibility wrapper: the model string only."""
    return derive_memory_choice(main_model).model
