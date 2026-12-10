"""Account configuration and credential lookup for mailctl.

The config holds no passwords. A password comes from an environment variable,
an OS keyring entry, or a user-supplied command.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Any

DEFAULT_CONFIG = Path.home() / ".config" / "magnolia" / "mail.json"


class ConfigError(RuntimeError):
    """A configuration or credential problem the user can fix."""


def load_config(path: str | None = None) -> dict[str, Any]:
    config_path = Path(path).expanduser() if path else DEFAULT_CONFIG
    if not config_path.is_file():
        raise ConfigError(
            f"mail config not found: {config_path}\n"
            "Copy projects/mail/mail.json.example there and fill in both accounts."
        )
    try:
        data = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"cannot read {config_path}: {exc}") from exc
    accounts = data.get("accounts") if isinstance(data, dict) else None
    if not isinstance(accounts, dict) or not accounts:
        raise ConfigError(f"{config_path}: expected a non-empty 'accounts' object")
    return data


def resolve_account(config: dict[str, Any], name: str | None) -> tuple[str, dict[str, Any]]:
    accounts = config["accounts"]
    if name:
        account = accounts.get(name)
        if not isinstance(account, dict):
            raise ConfigError(
                f"unknown account {name!r}; known: {', '.join(sorted(accounts))}"
            )
        return name, account
    default = config.get("default_account")
    if isinstance(default, str) and default in accounts:
        return default, accounts[default]
    if len(accounts) == 1:
        only = next(iter(accounts))
        return only, accounts[only]
    raise ConfigError(
        "choose --account; config has: " + ", ".join(sorted(accounts))
    )


def _keyring_lookup(account_name: str) -> str | None:
    if shutil.which("secret-tool"):
        proc = subprocess.run(
            ["secret-tool", "lookup", "service", "magnolia-mail",
             "account", account_name],
            capture_output=True, text=True, timeout=10,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    if shutil.which("security"):
        proc = subprocess.run(
            ["security", "find-generic-password", "-s", "magnolia-mail",
             "-a", account_name, "-w"],
            capture_output=True, text=True, timeout=10,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    return None


def password_for(account_name: str, account: dict[str, Any]) -> str:
    env_name = account.get("password_env")
    if isinstance(env_name, str) and env_name:
        value = os.environ.get(env_name)
        if value:
            return value
    command = account.get("password_command")
    if isinstance(command, list) and command:
        try:
            proc = subprocess.run(
                [str(part) for part in command],
                capture_output=True, text=True, timeout=30,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ConfigError(f"password_command failed for {account_name}: {exc}") from exc
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    if isinstance(command, str) and command:
        try:
            proc = subprocess.run(
                shlex.split(command),
                capture_output=True, text=True, timeout=30,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ConfigError(f"password_command failed for {account_name}: {exc}") from exc
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    keyring = _keyring_lookup(account_name)
    if keyring:
        return keyring
    hint = f"set {env_name}" if env_name else "set password_env"
    raise ConfigError(
        f"no password for account {account_name!r}: {hint}, add password_command, "
        "or store it with secret-tool/security (service magnolia-mail)"
    )
