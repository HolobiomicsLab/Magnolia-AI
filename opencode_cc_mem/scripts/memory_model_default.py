"""Derive the memory model from the main model.

The user makes one model decision. This module turns that choice into the
memory model the installer will verify:

1. a cheap-class main model is reused for memory;
2. otherwise the same provider's cheap model is used;
3. a provider with no entry reuses the main model.

The caller must verify the result with one real call before enabling memory.
Nothing here decides whether a call works.
"""

from __future__ import annotations

# Matched on the model id AFTER the provider prefix, so a provider named
# ``minimax`` does not look like a ``mini`` model.
CHEAP_KEYWORDS = ("flash", "mini", "haiku", "free", "nano", "lite")

CHEAP_BY_PROVIDER: dict[str, str] = {
    "deepseek": "deepseek-flash",
    "anthropic": "claude-haiku-4-5",
    "openai": "gpt-4o-mini",
    "opencode-go": "opencode-go/deepseek-v4.1-flash",
    "opencode": "opencode/deepseek-v4.1-flash-free",
    "kimi": "kimi-k3",
    "zai": "glm-5.3-flash",
    "mistral": "mistral-small-latest",
    "google": "gemini-2.5-flash",
}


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


def is_cheap(model: str) -> bool:
    """True when the model id looks like a cheap class."""
    mid = model_id(model)
    return any(word in mid for word in CHEAP_KEYWORDS)


def derive_memory_model(main_model: str) -> str:
    """The memory model to try for ``main_model``.

    A cheap main model is reused. Otherwise the same provider's cheap model is
    used, and an unknown provider reuses the main model. The caller verifies
    the result with one real call.
    """
    main = (main_model or "").strip()
    if not main:
        return ""
    if is_cheap(main):
        return main
    provider = provider_of(main)
    if provider in CHEAP_BY_PROVIDER:
        return CHEAP_BY_PROVIDER[provider]
    return main
