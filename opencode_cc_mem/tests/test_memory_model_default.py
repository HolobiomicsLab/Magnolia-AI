"""Tests for the one-model-decision derivation.

The important contract is not just the returned string: it is the provider the
memory client will route it to. ``compchem_memory.llm._provider_for_model`` is
the authority, so each case checks against it.
"""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from memory_model_default import (  # noqa: E402
    derive_memory_choice,
    derive_memory_model,
    is_cheap,
    model_id,
    provider_key,
    provider_of,
)

from compchem_memory.llm import _provider_for_model  # noqa: E402


def routed(choice):
    """The provider the client uses: explicit, else derived from the model."""
    return choice.provider or _provider_for_model(choice.model)


def test_provider_and_model_id_split_once():
    assert provider_of("opencode-go/deepseek-v4.1-flash") == "opencode-go"
    assert model_id("opencode-go/deepseek-v4.1-flash") == "deepseek-v4.1-flash"
    assert provider_of("deepseek-flash") == ""
    assert model_id("deepseek-flash") == "deepseek-flash"
    assert provider_key("zai-coding-plan/glm-5.3-flash") == "zai"
    assert provider_key("kimi-for-coding/k3") == "kimi"
    assert provider_key("deepseek-flash") == "deepseek"


def test_cheap_match_uses_the_model_id_not_the_provider():
    assert is_cheap("opencode-go/deepseek-v4.1-flash")
    assert is_cheap("anthropic/claude-haiku-4-5")
    assert is_cheap("openai/gpt-4o-mini")
    assert is_cheap("google/gemini-2.5-flash-lite")
    # The provider name contains "mini" but the model does not.
    assert not is_cheap("minimax/m2")


@pytest.mark.parametrize(
    "main, model, provider",
    [
        # A cheap main model is reused, in the client's routing form.
        ("opencode-go/deepseek-v4.1-flash", "opencode-go/deepseek-v4.1-flash", "opencode-go"),
        ("opencode/deepseek-v4.1-flash-free", "opencode/deepseek-v4.1-flash-free", "opencode"),
        ("anthropic/claude-haiku-4-5", "claude-haiku-4-5", "anthropic"),
        ("openai/gpt-4o-mini", "gpt-4o-mini", "openai"),
        ("deepseek/deepseek-flash", "deepseek-flash", "deepseek"),
        ("openrouter/deepseek/deepseek-v4.1-flash", "deepseek/deepseek-v4.1-flash", "openrouter"),
        # A bare legacy id stays bare and routes by its prefix.
        ("deepseek-flash", "deepseek-flash", "deepseek"),
        ("claude-haiku-4-5", "claude-haiku-4-5", "anthropic"),
        # An expensive main model takes the same provider's cheap model.
        ("anthropic/claude-sonnet-4", "claude-haiku-4-5-20251001", "anthropic"),
        ("openai/gpt-5.1", "gpt-4o-mini", "openai"),
        ("deepseek/deepseek-v4-pro", "deepseek-flash", "deepseek"),
        ("kimi-for-coding/kimi-k2", "k3", "kimi"),
        ("zai-coding-plan/glm-5.2", "glm-5.3-flash", "zai"),
        ("openrouter/anthropic/claude-opus-4", "deepseek/deepseek-v4.1-flash", "openrouter"),
        ("opencode-go/deepseek-v4-pro", "opencode-go/deepseek-v4.1-flash", "opencode-go"),
        ("opencode/deepseek-v4-pro", "opencode/deepseek-v4.1-flash-free", "opencode"),
    ],
)
def test_derived_choice_routes_to_the_intended_provider(main, model, provider):
    choice = derive_memory_choice(main)
    assert choice.model == model
    assert routed(choice) == provider


@pytest.mark.parametrize(
    "main",
    [
        "google/gemini-2.5-flash",
        "minimax/m2",
        "ollama/qwen3:32b",
        "proxy/lab-model",
    ],
)
def test_unsupported_provider_goes_through_the_opencode_cli(main):
    choice = derive_memory_choice(main)
    assert choice.model == main
    assert choice.provider == "opencode"


def test_empty_main_model():
    assert derive_memory_choice("") == derive_memory_choice("   ")
    assert derive_memory_model("") == ""
