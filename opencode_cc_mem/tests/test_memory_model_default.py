"""Tests for the one-model-decision derivation."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from memory_model_default import (  # noqa: E402
    derive_memory_model,
    is_cheap,
    model_id,
    provider_of,
)


def test_provider_and_model_id_split_once():
    assert provider_of("opencode-go/deepseek-v4.1-flash") == "opencode-go"
    assert model_id("opencode-go/deepseek-v4.1-flash") == "deepseek-v4.1-flash"
    assert provider_of("deepseek-flash") == ""
    assert model_id("deepseek-flash") == "deepseek-flash"


def test_cheap_match_uses_the_model_id_not_the_provider():
    assert is_cheap("opencode-go/deepseek-v4.1-flash")
    assert is_cheap("anthropic/claude-haiku-4-5")
    assert is_cheap("openai/gpt-4o-mini")
    assert is_cheap("google/gemini-2.5-flash-lite")
    # The provider name contains "mini" but the model does not.
    assert not is_cheap("minimax/m2")


def test_cheap_main_is_reused():
    for model in (
        "opencode-go/deepseek-v4.1-flash",
        "deepseek-flash",
        "anthropic/claude-haiku-4-5",
        "openai/gpt-4o-mini",
        "opencode/deepseek-v4.1-flash-free",
    ):
        assert derive_memory_model(model) == model


def test_expensive_main_takes_the_same_provider_cheap_model():
    assert (
        derive_memory_model("opencode-go/deepseek-v4-pro")
        == "opencode-go/deepseek-v4.1-flash"
    )
    assert derive_memory_model("anthropic/claude-sonnet-4") == "claude-haiku-4-5"
    assert derive_memory_model("openai/gpt-5.1") == "gpt-4o-mini"
    assert derive_memory_model("deepseek/deepseek-v4-pro") == "deepseek-flash"


def test_unknown_provider_reuses_the_main_model():
    assert derive_memory_model("minimax/m2") == "minimax/m2"
    assert derive_memory_model("ollama/qwen3:32b") == "ollama/qwen3:32b"
    assert derive_memory_model("proxy/lab-model") == "proxy/lab-model"


def test_empty_main_model():
    assert derive_memory_model("") == ""
    assert derive_memory_model("   ") == ""
