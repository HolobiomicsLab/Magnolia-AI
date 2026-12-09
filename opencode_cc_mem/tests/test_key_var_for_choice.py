"""The setup key-var mapping must mirror compchem_memory.llm routing."""

import shlex
import subprocess
from pathlib import Path

import pytest

LAUNCHER = Path(__file__).resolve().parents[1] / "softwares" / "bin" / "magnolia"


def _function_text() -> str:
    text = LAUNCHER.read_text(encoding="utf-8")
    start = text.index("_key_var_for_choice() {")
    end = text.index("\n}\n", start) + 3
    return text[start:end]


def _call(model: str, provider: str) -> str:
    script = (
        _function_text()
        + "\n_key_var_for_choice "
        + shlex.quote(model)
        + " "
        + shlex.quote(provider)
        + "\n"
    )
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


@pytest.mark.parametrize(
    "model, provider, expected",
    [
        # OpenCode never asks for a vendor key.
        ("opencode-go/deepseek-v4.1-flash", "", ""),
        ("opencode/deepseek-v4.1-flash-free", "", ""),
        ("google/gemini-2.5-flash", "opencode", ""),
        # A vendor/model with no explicit provider routes to OpenRouter.
        ("deepseek/deepseek-v4.1-flash", "", "OPENROUTER_API_KEY"),
        # Direct providers get their own key, bare or with an explicit provider.
        ("claude-haiku-4-5-20251001", "", "ANTHROPIC_API_KEY"),
        ("deepseek-flash", "deepseek", "DEEPSEEK_API_KEY"),
        ("glm-5.3-flash", "zai", "ZHIPU_API_KEY"),
        ("k3", "", "KIMI_API_KEY"),
        # Unknown models ask for nothing.
        ("mystery-model", "", ""),
    ],
)
def test_key_var_mapping(model, provider, expected):
    assert _call(model, provider) == expected
