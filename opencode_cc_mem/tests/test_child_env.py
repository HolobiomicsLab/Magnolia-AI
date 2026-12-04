import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from campaign_runner.child_env import (  # noqa: E402
    is_secret,
    opencode_env,
    provider_key_name,
    provider_key_names,
    script_env,
)


def _base():
    return {
        "PATH": "/usr/bin:/bin",
        "HOME": "/home/operator",
        "MAGNOLIA_PROJECT_DIR": "/project",
        "DEEPSEEK_API_KEY": "deepseek-secret",
        "OPENAI_API_KEY": "openai-secret",
        "MISTRAL_API_KEY": "mistral-secret",
        "OPENCODE_GO_API_KEY": "go-secret",
        "UNRELATED_SETTING": "keep-me-out",
    }


def test_provider_key_name():
    assert provider_key_name("deepseek/deepseek-flash") == "DEEPSEEK_API_KEY"
    assert provider_key_name("opencode-go/deepseek-v4.1-flash") == "OPENCODE_GO_API_KEY"
    assert provider_key_name("mistral/mistral-large-4-0") == "MISTRAL_API_KEY"
    assert provider_key_name("unknown/model") is None
    assert provider_key_name(None) is None
    assert provider_key_names("glm-5.3") == ("ZHIPU_API_KEY", "ZAI_API_KEY")


def test_is_secret():
    assert is_secret("MISTRAL_API_KEY")
    assert is_secret("SOME_AUTH_TOKEN")
    assert is_secret("MY_PASSWORD")
    assert not is_secret("PATH")
    assert not is_secret("MAGNOLIA_PROJECT_DIR")


def test_opencode_env_keeps_system_and_named_memory_key_only():
    config = {
        "mcp": {
            "servers": {
                "compchem-memory": {
                    "environment": {
                        "MAGNOLIA_MEMORY_MODEL": "opencode-go/deepseek-v4.1-flash"
                    }
                }
            }
        }
    }
    env = opencode_env(_base(), config=config)
    assert env["PATH"] == "/usr/bin:/bin"
    assert env["HOME"] == "/home/operator"
    assert env["MAGNOLIA_PROJECT_DIR"] == "/project"
    assert env["OPENCODE_GO_API_KEY"] == "go-secret"
    assert "DEEPSEEK_API_KEY" not in env
    assert "OPENAI_API_KEY" not in env
    assert "MISTRAL_API_KEY" not in env
    assert "UNRELATED_SETTING" not in env


def test_opencode_env_keeps_a_key_referenced_by_the_config():
    config = {
        "provider": {
            "mistral": {"options": {"apiKey": "{env:MISTRAL_API_KEY}"}}
        }
    }
    env = opencode_env(_base(), config=config, include_memory_key=False)
    assert env["MISTRAL_API_KEY"] == "mistral-secret"
    assert "OPENAI_API_KEY" not in env


def test_opencode_env_explicit_allow_keeps_a_named_secret():
    base = {**_base(), "OPENCODE_SERVER_PASSWORD": "server-secret"}
    env = opencode_env(
        base,
        allow=["OPENCODE_SERVER_PASSWORD"],
        include_memory_key=False,
    )
    assert env["OPENCODE_SERVER_PASSWORD"] == "server-secret"
    assert "MISTRAL_API_KEY" not in env


def test_opencode_env_keeps_the_key_of_an_explicit_model():
    env = opencode_env(
        _base(),
        allow=["mistral/mistral-large-4-0"],
        include_memory_key=False,
    )
    assert env["MISTRAL_API_KEY"] == "mistral-secret"
    assert "OPENAI_API_KEY" not in env
    assert "DEEPSEEK_API_KEY" not in env


def test_opencode_env_keeps_runtime_plumbing():
    base = {
        **_base(),
        "PYTHONPATH": "/worktree/src",
        "NODE_OPTIONS": "--max-old-space-size=4096",
    }
    env = opencode_env(base, include_memory_key=False)
    assert env["PYTHONPATH"] == "/worktree/src"
    assert env["NODE_OPTIONS"] == "--max-old-space-size=4096"
    assert "MISTRAL_API_KEY" not in env


def test_opencode_env_honours_the_operator_allow_list(monkeypatch):
    monkeypatch.setenv("MAGNOLIA_CHILD_ENV_ALLOW", "OPENAI_API_KEY")
    env = opencode_env(_base(), include_memory_key=False)
    assert env["OPENAI_API_KEY"] == "openai-secret"
    assert "MISTRAL_API_KEY" not in env


def test_opencode_env_without_memory_config_keeps_the_documented_default():
    env = opencode_env(_base(), include_memory_key=True)
    assert env["DEEPSEEK_API_KEY"] == "deepseek-secret"
    assert "OPENAI_API_KEY" not in env


def test_opencode_env_accepts_json_text():
    config = '{"provider":{"x":{"options":{"apiKey":"{env:OPENAI_API_KEY}"}}}}'
    env = opencode_env(_base(), config=config, include_memory_key=False)
    assert env["OPENAI_API_KEY"] == "openai-secret"
    assert "MISTRAL_API_KEY" not in env


def test_opencode_env_reads_the_memory_model_from_json_text():
    config = (
        '{"mcp":{"servers":{"compchem-memory":{"environment":'
        '{"MAGNOLIA_MEMORY_MODEL":"opencode-go/deepseek-v4.1-flash"}}}}}'
    )
    env = opencode_env(_base(), config=config)
    assert env["OPENCODE_GO_API_KEY"] == "go-secret"
    assert "MISTRAL_API_KEY" not in env


def test_opencode_env_keeps_the_critic_key_when_the_critic_runs():
    base = {**_base(), "MAGNOLIA_CRITIC": "1", "MAGNOLIA_CRITIC_MODEL": "deepseek-chat"}
    env = opencode_env(base, include_memory_key=False)
    assert env["DEEPSEEK_API_KEY"] == "deepseek-secret"
    assert "MISTRAL_API_KEY" not in env


def test_opencode_env_drops_the_critic_key_when_the_critic_is_off():
    base = {**_base(), "MAGNOLIA_CRITIC": "0", "MAGNOLIA_CRITIC_MODEL": "deepseek-chat"}
    env = opencode_env(base, include_memory_key=False)
    assert "DEEPSEEK_API_KEY" not in env


def test_script_env_keeps_the_operator_environment_but_drops_secrets():
    env = script_env(_base())
    assert env["PATH"] == "/usr/bin:/bin"
    assert env["UNRELATED_SETTING"] == "keep-me-out"
    assert env["MAGNOLIA_PROJECT_DIR"] == "/project"
    assert "MISTRAL_API_KEY" not in env
    assert "OPENAI_API_KEY" not in env
    assert "DEEPSEEK_API_KEY" not in env
    assert "OPENCODE_GO_API_KEY" not in env


def test_script_env_honours_the_operator_allow_list(monkeypatch):
    monkeypatch.setenv("MAGNOLIA_CHILD_ENV_ALLOW", "MISTRAL_API_KEY")
    env = script_env(_base())
    assert env["MISTRAL_API_KEY"] == "mistral-secret"
    assert "OPENAI_API_KEY" not in env
