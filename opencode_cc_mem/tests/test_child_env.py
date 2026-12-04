import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from campaign_runner.child_env import (  # noqa: E402
    is_secret,
    memory_provider,
    opencode_env,
    opencode_provider,
    provider_key_name,
    script_env,
)


def _base():
    return {
        "PATH": "/usr/bin:/bin",
        "HOME": "/home/operator",
        "MAGNOLIA_PROJECT_DIR": "/project",
        "OPENCODE_DB": "/db",
        "LC_CUSTOM_TEST": "C",
        "DEEPSEEK_API_KEY": "deepseek-secret",
        "OPENAI_API_KEY": "openai-secret",
        "MISTRAL_API_KEY": "mistral-secret",
        "OPENCODE_GO_API_KEY": "go-secret",
        "UNRELATED_SETTING": "keep-me-out",
    }


def test_is_secret_covers_tokens_and_lowercase():
    assert is_secret("MISTRAL_API_KEY")
    assert is_secret("MAGNOLIA_MEMORY_SERVICE_TOKEN")
    assert is_secret("CLAUDE_CODE_OAUTH_TOKEN")
    assert is_secret("some_secret_key")
    assert is_secret("my_passwd")
    assert is_secret("db_credentials")
    assert not is_secret("PATH")
    assert not is_secret("MAGNOLIA_PROJECT_DIR")
    assert not is_secret("SOME_TOKENS")


def test_opencode_provider():
    assert opencode_provider("deepseek/deepseek-flash") == "deepseek"
    assert opencode_provider("opencode-go/deepseek-v4.1-flash") == "opencode"
    assert opencode_provider("mistral/mistral-large-4-0") == "mistral"
    assert opencode_provider("unknown/model") is None
    assert opencode_provider("no-slash") is None


def test_provider_key_name():
    assert provider_key_name("deepseek/deepseek-flash") == "DEEPSEEK_API_KEY"
    assert provider_key_name("mistral/mistral-large-4-0") == "MISTRAL_API_KEY"
    assert provider_key_name("unknown/model") is None
    assert provider_key_name(None) is None


MEMORY_MODELS = (
    "deepseek-flash",
    "deepseek/deepseek-v4.1-flash",
    "opencode-go/deepseek-v4.1-flash",
    "opencode/deepseek-v4.1-flash-free",
    "claude-haiku-4-5",
    "gpt-4o-mini",
    "kimi-k3",
    "mistral-large-latest",
    "ministral-8b",
    "glm-5.3",
    "unknown-model",
)


@pytest.mark.parametrize("model", MEMORY_MODELS)
def test_memory_provider_matches_the_memory_client(model):
    from compchem_memory.llm import _provider_for_model

    assert memory_provider(model) == _provider_for_model(model)


def test_memory_provider_honours_an_explicit_provider():
    assert memory_provider("deepseek-flash", "openrouter") == "openrouter"
    assert memory_provider("deepseek/deepseek-v4.1-flash", "deepseek") == "deepseek"


def test_opencode_env_provider_only_keeps_the_provider_key():
    base = {
        "PATH": "/bin",
        "MISTRAL_API_KEY": "mistral-secret",
        "MAGNOLIA_MEMORY_PROVIDER": "mistral",
    }
    env = opencode_env(base)
    assert env["MISTRAL_API_KEY"] == "mistral-secret"


def test_opencode_env_opencode_go_provider_alias_keeps_the_go_key():
    base = {
        "PATH": "/bin",
        "OPENCODE_GO_API_KEY": "go-secret",
        "DEEPSEEK_API_KEY": "deepseek-secret",
        "MAGNOLIA_MEMORY_PROVIDER": "opencode-go",
        "MAGNOLIA_MEMORY_MODEL": "deepseek-v4.1-flash",
    }
    env = opencode_env(base)
    assert env["OPENCODE_GO_API_KEY"] == "go-secret"
    assert "DEEPSEEK_API_KEY" not in env


def test_opencode_env_legacy_memory_model_keeps_the_key():
    base = {
        "PATH": "/bin",
        "MISTRAL_API_KEY": "mistral-secret",
        "MAGNOLIA_LLM_MODEL": "mistral-large-latest",
    }
    env = opencode_env(base)
    assert env["MISTRAL_API_KEY"] == "mistral-secret"


def test_opencode_env_keeps_system_and_memory_key_only():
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
    assert env["OPENCODE_DB"] == "/db"
    assert env["LC_CUSTOM_TEST"] == "C"
    assert env["OPENCODE_GO_API_KEY"] == "go-secret"
    assert "DEEPSEEK_API_KEY" not in env
    assert "OPENAI_API_KEY" not in env
    assert "MISTRAL_API_KEY" not in env
    assert "UNRELATED_SETTING" not in env


def test_opencode_env_reads_the_base_not_the_global_environ(monkeypatch):
    for name in ("MAGNOLIA_PROJECT_DIR", "OPENCODE_DB", "LC_CUSTOM_TEST"):
        monkeypatch.delenv(name, raising=False)
    env = opencode_env(_base(), include_memory_key=False)
    assert env["MAGNOLIA_PROJECT_DIR"] == "/project"
    assert env["OPENCODE_DB"] == "/db"
    assert env["LC_CUSTOM_TEST"] == "C"


def test_opencode_env_openrouter_memory_keeps_the_openrouter_key():
    base = {**_base(), "OPENROUTER_API_KEY": "or-secret"}
    config = {
        "mcp": {
            "servers": {
                "compchem-memory": {
                    "environment": {
                        "MAGNOLIA_MEMORY_MODEL": "deepseek/deepseek-v4.1-flash"
                    }
                }
            }
        }
    }
    env = opencode_env(base, config=config)
    assert env["OPENROUTER_API_KEY"] == "or-secret"
    assert "DEEPSEEK_API_KEY" not in env


def test_opencode_env_keeps_the_provider_base_url():
    base = {**_base(), "DEEPSEEK_BASE_URL": "https://proxy.example/v1"}
    config = {
        "mcp": {
            "servers": {
                "compchem-memory": {
                    "environment": {"MAGNOLIA_MEMORY_MODEL": "deepseek-flash"}
                }
            }
        }
    }
    env = opencode_env(base, config=config)
    assert env["DEEPSEEK_API_KEY"] == "deepseek-secret"
    assert env["DEEPSEEK_BASE_URL"] == "https://proxy.example/v1"


def test_opencode_env_keeps_the_kimi_plan_key():
    base = {**_base(), "KIMI_PLAN_MAGNOLIA_API_KEY": "kimi-plan", "KIMI_API_KEY": "kimi"}
    config = {
        "mcp": {
            "servers": {
                "compchem-memory": {
                    "environment": {"MAGNOLIA_MEMORY_MODEL": "kimi-k3"}
                }
            }
        }
    }
    env = opencode_env(base, config=config)
    assert env["KIMI_PLAN_MAGNOLIA_API_KEY"] == "kimi-plan"
    assert env["KIMI_API_KEY"] == "kimi"


def test_opencode_env_keeps_the_zai_base_url():
    base = {**_base(), "ZAI_API_KEY": "zai", "ZAI_BASE_URL": "https://coding"}
    config = {
        "mcp": {
            "servers": {
                "compchem-memory": {
                    "environment": {"MAGNOLIA_MEMORY_MODEL": "glm-5.3"}
                }
            }
        }
    }
    env = opencode_env(base, config=config)
    assert env["ZAI_API_KEY"] == "zai"
    assert env["ZAI_BASE_URL"] == "https://coding"


def test_opencode_env_allow_is_an_exact_name_not_a_model():
    base = {**_base(), "OPENAI_BASE_URL": "http://proxy"}
    env = opencode_env(
        base,
        allow=["OPENAI_BASE_URL"],
        include_memory_key=False,
    )
    assert env["OPENAI_BASE_URL"] == "http://proxy"
    assert "OPENAI_API_KEY" not in env


def test_opencode_env_models_derive_the_provider_key():
    env = opencode_env(
        _base(),
        models=["openai/gpt-4o"],
        include_memory_key=False,
    )
    assert env["OPENAI_API_KEY"] == "openai-secret"
    assert "MISTRAL_API_KEY" not in env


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


def test_opencode_env_honours_the_operator_allow_list():
    base = {**_base(), "MAGNOLIA_CHILD_ENV_ALLOW": "OPENAI_API_KEY"}
    env = opencode_env(base, include_memory_key=False)
    assert env["OPENAI_API_KEY"] == "openai-secret"
    assert "MISTRAL_API_KEY" not in env


def test_opencode_env_without_memory_config_keeps_the_documented_default():
    env = opencode_env(_base(), include_memory_key=True)
    assert env["DEEPSEEK_API_KEY"] == "deepseek-secret"
    assert "OPENAI_API_KEY" not in env


def test_opencode_env_with_mcp_but_no_memory_server_keeps_no_memory_key():
    config = {"mcp": {"servers": {"other": {"command": ["x"]}}}}
    env = opencode_env(_base(), config=config)
    assert "DEEPSEEK_API_KEY" not in env
    assert "OPENCODE_GO_API_KEY" not in env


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
    base = {
        **_base(),
        "MAGNOLIA_MEMORY_SERVICE_TOKEN": "service-token",
        "CLAUDE_CODE_OAUTH_TOKEN": "claude-token",
    }
    env = script_env(base)
    assert env["PATH"] == "/usr/bin:/bin"
    assert env["UNRELATED_SETTING"] == "keep-me-out"
    assert env["MAGNOLIA_PROJECT_DIR"] == "/project"
    assert "MISTRAL_API_KEY" not in env
    assert "OPENAI_API_KEY" not in env
    assert "DEEPSEEK_API_KEY" not in env
    assert "OPENCODE_GO_API_KEY" not in env
    assert "MAGNOLIA_MEMORY_SERVICE_TOKEN" not in env
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in env


def test_script_env_does_not_inherit_the_opencode_allow_list():
    base = {**_base(), "MAGNOLIA_CHILD_ENV_ALLOW": "MISTRAL_API_KEY"}
    env = script_env(base)
    assert "MISTRAL_API_KEY" not in env


def test_script_env_honours_its_own_allow_list():
    base = {**_base(), "MAGNOLIA_SCRIPT_ENV_ALLOW": "MISTRAL_API_KEY"}
    env = script_env(base)
    assert env["MISTRAL_API_KEY"] == "mistral-secret"
    assert "OPENAI_API_KEY" not in env
