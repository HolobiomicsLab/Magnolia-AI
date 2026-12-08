"""LLM integration: provider-aware (DeepSeek / Anthropic / OpenAI / Kimi /
OpenRouter / Mistral / Z.ai / OpenCode Go / OpenCode CLI).

Magnolia uses the LLM for memory extraction, retrieval re-ranking,
compaction, and (via the magnolia wrapper) GOAL.md scaffolding. Until
2026-05-30 this module was hardcoded to Anthropic, which silently
failed when the operator only had DeepSeek / OpenAI keys configured —
the heuristic fallback then flooded staging with content-free entries
(see commit cab67c0). This rewrite makes the provider negotiable.

## Resolution order

The single user-facing knob is `MAGNOLIA_LLM_MODEL` — the provider is
*derived from the model name* (step 2) and normally never configured.

1. `MAGNOLIA_MEMORY_PROVIDER` (`deepseek`/`anthropic`/`openai`/`kimi`/
   `openrouter`/`mistral`/`zai`/`opencode`/`opencode-go`) —
   explicit override, for proxy/OpenAI-compatible endpoints where the model
   name does not identify the vendor. Not part of normal setup.
2. Model-name prefix: `deepseek-*` → deepseek, `claude*` → anthropic,
   `gpt-*`/`o1-*`/`o3-*`/`o4-*`/`chatgpt*` → openai, `kimi*`/`k3*`/
   `moonshot*` → kimi, `mistral*`/`ministral*`/`magistral*`/`devstral*`/
   `codestral*`/`pixtral*`/`open-mistral*` → mistral, `glm*` → zai,
   `opencode-go/*` → the OpenCode Go HTTP endpoint, `opencode/*` → the
   authenticated OpenCode CLI, and any other `vendor/model` id → openrouter.
3. Autodetect by first key present, in order: `MAGNOLIA_LLM_API_KEY`
   (backward-compat: this was the old hardcoded Anthropic path) →
   `DEEPSEEK_API_KEY` → `OPENCODE_GO_API_KEY` / `OPENCODE_API_KEY` →
   `ANTHROPIC_API_KEY` → `OPENAI_API_KEY` → Kimi
   (`KIMI_PLAN_MAGNOLIA_API_KEY` / `KIMI_API_KEY`) → `OPENROUTER_API_KEY`
   → `MISTRAL_API_KEY` → Z.ai (`ZHIPU_API_KEY` / `ZAI_API_KEY`). DeepSeek-first is
   intentional: it's the cheapest and the most commonly-configured key in
   the Magnolia user environment. Later providers never hijack an existing
   setup: adding a Kimi, Mistral or Z.ai key changes nothing until it is
   selected explicitly (`MAGNOLIA_MEMORY_PROVIDER`) or by model name.
4. No `MAGNOLIA_LLM_MODEL` → the per-provider default model.

## Configuration

- `MAGNOLIA_MEMORY_MODEL` — the only user-facing knob: which model does the
  memory/background work. (The old name `MAGNOLIA_LLM_MODEL` still works but
  warns once — it read as "the LLM model", ambiguous with the main agent
  model configured in opencode.)
- `MAGNOLIA_MEMORY_PROVIDER` — explicit provider override for proxy /
  OpenAI-compatible endpoints where the model name doesn't identify the
  vendor. (Legacy `MAGNOLIA_LLM_PROVIDER` still honored, warns once.)
- `DEEPSEEK_BASE_URL` / `OPENAI_BASE_URL` / `KIMI_BASE_URL` /
  `OPENROUTER_BASE_URL` / `MISTRAL_BASE_URL` / `ZAI_BASE_URL` /
  `OPENCODE_GO_BASE_URL` override the API base URL; `/v1` is appended
  automatically if no `/vN` suffix is present (DeepSeek's docs show both forms).
- `MAGNOLIA_MEMORY_HTTP_TIMEOUT` overrides the HTTP read timeout in seconds.
  The default scales with `max_tokens` (30 s + 1 s per 40 output tokens,
  capped at 300 s) — a fixed 60 s cut off the handover's 8000-token rewrite.
- OpenCode Go uses the OpenAI-compatible endpoint
  `https://opencode.ai/inference/go/openai/v1` with `OPENCODE_GO_API_KEY`
  and the required `x-opencode-session` header, which this client adds.
  If the key is missing, the call falls back to the authenticated OpenCode
  CLI. `opencode/*` models always use the CLI.
- Mistral (`https://api.mistral.ai/v1`): a key created in Mistral Studio draws
  on the account's plan, whose monthly usage is shared across Vibe, Studio and
  the API.
- Z.ai defaults to the pay-as-you-go endpoint (`https://api.z.ai/api/paas/v4`).
  A GLM Coding Plan key needs `ZAI_BASE_URL=https://api.z.ai/api/coding/paas/v4`;
  check the plan's terms before pointing background work at it.
- Kimi is the Kimi-for-Coding plan endpoint (`https://api.kimi.com/coding/v1`),
  which speaks the Anthropic Messages schema — key from
  `KIMI_PLAN_MAGNOLIA_API_KEY` (Magnolia-specific) or `KIMI_API_KEY`.
- All errors are swallowed and surface as `None` — callers must handle the
  None case. (The heuristic extractor and prompt-fallback in the wrapper
  both rely on this contract.)
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

import httpx

from compchem_memory.opencode_ingest import scrub_secrets

PROVIDER_DEEPSEEK = "deepseek"
PROVIDER_ANTHROPIC = "anthropic"
PROVIDER_OPENAI = "openai"
PROVIDER_KIMI = "kimi"
PROVIDER_OPENROUTER = "openrouter"
PROVIDER_MISTRAL = "mistral"
PROVIDER_ZAI = "zai"
PROVIDER_OPENCODE = "opencode"
PROVIDER_OPENCODE_GO = "opencode-go"

_VALID_PROVIDERS = {
    PROVIDER_DEEPSEEK, PROVIDER_ANTHROPIC, PROVIDER_OPENAI, PROVIDER_KIMI,
    PROVIDER_OPENROUTER, PROVIDER_MISTRAL, PROVIDER_ZAI, PROVIDER_OPENCODE,
    PROVIDER_OPENCODE_GO,
}

_DEFAULT_MODEL = {
    # deepseek-flash is the direct API's name for DeepSeek-V4.1-Flash (the
    # legacy deepseek-v4-flash alias is retired). Override per provider via
    # MAGNOLIA_MEMORY_MODEL (e.g. a future deepseek-v4-pro for higher recall).
    PROVIDER_DEEPSEEK: "deepseek-flash",
    PROVIDER_ANTHROPIC: "claude-haiku-4-5-20251001",
    PROVIDER_OPENAI: "gpt-4o-mini",
    # Kimi K3 on the Kimi-for-Coding plan endpoint (models.dev id "k3").
    PROVIDER_KIMI: "k3",
    # OpenRouter (openrouter.ai): any vendor/model id is accepted; default is
    # DeepSeek-V4.1-Flash via the gateway, same role as the direct provider.
    PROVIDER_OPENROUTER: "deepseek/deepseek-v4.1-flash",
    # Cheapest current general model on each (models.dev, 2026-11-15).
    PROVIDER_MISTRAL: "mistral-small-latest",
    PROVIDER_ZAI: "glm-5.3-flash",
    # OpenCode CLI login (no separate Python API key; Go plan default).
    PROVIDER_OPENCODE: "opencode-go/deepseek-v4.1-flash",
    # OpenCode Go plan over its OpenAI-compatible HTTP endpoint (bare id).
    PROVIDER_OPENCODE_GO: "deepseek-v4.1-flash",
}

_DEFAULT_BASE = {
    PROVIDER_DEEPSEEK: "https://api.deepseek.com/v1",
    PROVIDER_OPENAI: "https://api.openai.com/v1",
    PROVIDER_KIMI: "https://api.kimi.com/coding/v1",
    PROVIDER_OPENROUTER: "https://openrouter.ai/api/v1",
    PROVIDER_MISTRAL: "https://api.mistral.ai/v1",
    PROVIDER_ZAI: "https://api.z.ai/api/paas/v4",
    PROVIDER_OPENCODE_GO: "https://opencode.ai/inference/go/openai/v1",
}

_BASE_URL_ENV = {
    PROVIDER_DEEPSEEK: "DEEPSEEK_BASE_URL",
    PROVIDER_OPENAI: "OPENAI_BASE_URL",
    PROVIDER_KIMI: "KIMI_BASE_URL",
    PROVIDER_OPENROUTER: "OPENROUTER_BASE_URL",
    PROVIDER_MISTRAL: "MISTRAL_BASE_URL",
    PROVIDER_ZAI: "ZAI_BASE_URL",
    PROVIDER_OPENCODE_GO: "OPENCODE_GO_BASE_URL",
}

# The Go endpoint requires this header. Any UUID is accepted (verified
# 2026-11-30: a random UUID returned 200; a non-UUID returned empty content).
_OPENCODE_GO_SESSION = str(uuid.uuid4())


def _explicit_provider() -> str | None:
    """A valid MAGNOLIA_MEMORY_PROVIDER, else None (invalid values fall
    through). Legacy MAGNOLIA_LLM_PROVIDER still honored with a warning."""
    raw = (os.environ.get("MAGNOLIA_MEMORY_PROVIDER") or "").strip().lower()
    if not raw:
        legacy = (os.environ.get("MAGNOLIA_LLM_PROVIDER") or "").strip()
        if legacy:
            print("[llm] MAGNOLIA_LLM_PROVIDER is deprecated; "
                  "rename it to MAGNOLIA_MEMORY_PROVIDER", file=sys.stderr)
            raw = legacy.lower()
    if raw in _VALID_PROVIDERS:
        return raw
    return None


def _autodetect_provider() -> str | None:
    """Provider from whichever API key is present (back-compat order)."""
    if os.environ.get("MAGNOLIA_LLM_API_KEY"):
        return PROVIDER_ANTHROPIC
    if os.environ.get("DEEPSEEK_API_KEY"):
        return PROVIDER_DEEPSEEK
    if os.environ.get("OPENCODE_GO_API_KEY") or os.environ.get("OPENCODE_API_KEY"):
        return PROVIDER_OPENCODE_GO
    if os.environ.get("ANTHROPIC_API_KEY"):
        return PROVIDER_ANTHROPIC
    if os.environ.get("OPENAI_API_KEY"):
        return PROVIDER_OPENAI
    if os.environ.get("KIMI_PLAN_MAGNOLIA_API_KEY") or os.environ.get("KIMI_API_KEY"):
        return PROVIDER_KIMI
    if os.environ.get("OPENROUTER_API_KEY"):
        return PROVIDER_OPENROUTER
    if os.environ.get("MISTRAL_API_KEY"):
        return PROVIDER_MISTRAL
    if os.environ.get("ZHIPU_API_KEY") or os.environ.get("ZAI_API_KEY"):
        return PROVIDER_ZAI
    return None


def _resolve_provider() -> str | None:
    """Pick a provider ignoring any model-name signal (back-compat helper)."""
    return _explicit_provider() or _autodetect_provider()


def _get_api_key(provider: str) -> str | None:
    if provider == PROVIDER_ANTHROPIC:
        return os.environ.get("MAGNOLIA_LLM_API_KEY") or os.environ.get("ANTHROPIC_API_KEY")
    if provider == PROVIDER_DEEPSEEK:
        return os.environ.get("DEEPSEEK_API_KEY")
    if provider == PROVIDER_OPENAI:
        return os.environ.get("OPENAI_API_KEY")
    if provider == PROVIDER_KIMI:
        # Magnolia-specific plan key first; KIMI_API_KEY is the models.dev convention.
        return os.environ.get("KIMI_PLAN_MAGNOLIA_API_KEY") or os.environ.get("KIMI_API_KEY")
    if provider == PROVIDER_OPENROUTER:
        return os.environ.get("OPENROUTER_API_KEY")
    if provider == PROVIDER_MISTRAL:
        return os.environ.get("MISTRAL_API_KEY")
    if provider == PROVIDER_ZAI:
        # ZHIPU_API_KEY is the name OpenCode/models.dev use for Z.ai.
        return os.environ.get("ZHIPU_API_KEY") or os.environ.get("ZAI_API_KEY")
    if provider == PROVIDER_OPENCODE_GO:
        # The user's bashrc name first; OPENCODE_API_KEY is the models.dev
        # env name for the same endpoint.
        return os.environ.get("OPENCODE_GO_API_KEY") or os.environ.get("OPENCODE_API_KEY")
    return None


# Unrendered-template and stub values. A past opencode.json shipped with
# "@@DISTILL_MODEL@@" left unrendered (2026-08-27 diagnosis): _get_model then
# returned the literal string, every LLM call 400'd, and handover/distill/
# re-ranking silently degraded to heuristics for weeks. Guard: treat such
# values as unset and fall back to the provider default.
_PLACEHOLDER_RE = re.compile(r"@@|\{\{|PLACEHOLDER|TBD_|_TBD|YOUR_|DISTILL_MODEL")

# Model-name prefix → provider. The model name is the single setup knob;
# the vendor follows from it (deepseek-* is obviously DeepSeek's, etc.).
_MODEL_PREFIX_PROVIDERS: tuple[tuple[str, str], ...] = (
    ("deepseek", PROVIDER_DEEPSEEK),
    ("claude", PROVIDER_ANTHROPIC),
    ("gpt-", PROVIDER_OPENAI),
    ("o1", PROVIDER_OPENAI),
    ("o3", PROVIDER_OPENAI),
    ("o4", PROVIDER_OPENAI),
    ("chatgpt", PROVIDER_OPENAI),
    ("kimi", PROVIDER_KIMI),
    ("k3", PROVIDER_KIMI),
    ("moonshot", PROVIDER_KIMI),
    ("mistral", PROVIDER_MISTRAL),
    ("ministral", PROVIDER_MISTRAL),
    ("magistral", PROVIDER_MISTRAL),
    ("devstral", PROVIDER_MISTRAL),
    ("codestral", PROVIDER_MISTRAL),
    ("pixtral", PROVIDER_MISTRAL),
    ("open-mistral", PROVIDER_MISTRAL),
    ("glm", PROVIDER_ZAI),
)


def _provider_for_model(model: str) -> str | None:
    m = model.strip().lower()
    # OpenCode Go plan over its HTTP endpoint (opencode-go/deepseek-v4.1-flash).
    # Check it before the CLI prefix and before the generic vendor/model rule.
    if m.startswith("opencode-go/"):
        return PROVIDER_OPENCODE_GO
    # OpenCode Zen / free models run through the user's authenticated
    # OpenCode CLI (opencode/deepseek-v4.1-flash-free).
    if m.startswith("opencode/"):
        return PROVIDER_OPENCODE
    # OpenRouter uses vendor/model ids (e.g. deepseek/deepseek-v4.1-flash).
    # Check the slash form BEFORE the plain-vendor prefixes so an OpenRouter
    # id is not hijacked by the direct provider with the same prefix.
    if "/" in m:
        return PROVIDER_OPENROUTER
    for prefix, provider in _MODEL_PREFIX_PROVIDERS:
        if m.startswith(prefix):
            return provider
    return None


def _strip_provider_prefix(provider: str, model: str) -> str:
    """The wire model id: ``opencode-go/deepseek-v4.1-flash`` -> ``deepseek-v4.1-flash``.

    Only the HTTP providers need the bare id. The CLI provider (``opencode``)
    passes the prefixed id to ``opencode run --model`` unchanged."""
    if provider != PROVIDER_OPENCODE_GO:
        return model
    prefix = f"{provider}/"
    return model[len(prefix):] if model.startswith(prefix) else model


def _requested_model() -> str | None:
    """The memory model from the environment, placeholder-guard applied.

    MAGNOLIA_MEMORY_MODEL is the name; legacy MAGNOLIA_LLM_MODEL still works
    but warns once. Returns None when unset or placeholder-looking (caller
    then uses the provider default) — an unrendered '@@...@@' must never
    reach an API call (it 400s every call and silently degrades memory work;
    2026-08 freeze)."""
    raw = (os.environ.get("MAGNOLIA_MEMORY_MODEL") or "").strip()
    if not raw:
        legacy = (os.environ.get("MAGNOLIA_LLM_MODEL") or "").strip()
        if legacy:
            print("[llm] MAGNOLIA_LLM_MODEL is deprecated; "
                  "rename it to MAGNOLIA_MEMORY_MODEL", file=sys.stderr)
            raw = legacy
    if raw and _PLACEHOLDER_RE.search(raw):
        print(f"[llm] memory model {raw!r} looks like an unrendered "
              f"placeholder; ignoring it", file=sys.stderr)
        return None
    return raw or None


def _resolve_call() -> tuple[str | None, str | None]:
    """Full (provider, model) resolution per the documented order:
    explicit provider → model-name prefix → key autodetect; default model
    when none requested. (None, None) when nothing is configured."""
    model = _requested_model()
    provider = (
        _explicit_provider()
        or (model and _provider_for_model(model))
        or _autodetect_provider()
    )
    if not provider:
        return None, None
    return provider, _strip_provider_prefix(
        provider, model or _DEFAULT_MODEL[provider])


def _get_model(provider: str) -> str:
    return _strip_provider_prefix(
        provider, _requested_model() or _DEFAULT_MODEL[provider])


def _get_base_url(provider: str) -> str:
    env_name = _BASE_URL_ENV.get(provider)
    if env_name and (raw := os.environ.get(env_name)):
        base = raw.rstrip("/")
        if not re.search(r"/v\d+$", base):
            base += "/v1"
        return base
    return _DEFAULT_BASE[provider]


def _http_timeout(max_tokens: int) -> float:
    """HTTP read timeout scaled to the requested output size.

    A fixed 60 s cut off the handover's 8000-token whole-state rewrite
    (2026-12-02: ReadTimeout on every merge attempt). The default is
    30 s + 1 s per 40 output tokens, capped at 300 s.
    MAGNOLIA_MEMORY_HTTP_TIMEOUT overrides it, in seconds.
    """
    raw = (os.environ.get("MAGNOLIA_MEMORY_HTTP_TIMEOUT") or "").strip()
    if raw:
        try:
            return max(5.0, float(raw))
        except ValueError:
            pass
    return min(300.0, max(60.0, 30.0 + max_tokens / 40.0))


@dataclass(frozen=True)
class Route:
    """One resolved provider endpoint and its wire schema."""

    provider: str
    model: str
    url: str
    key: str = field(repr=False)
    schema: Literal["openai", "anthropic"]


@dataclass(frozen=True)
class CallResult:
    """The observable outcome of a route call, including contained errors."""

    text: str | None
    finish_reason: str | None
    resolved_model: str | None
    error: str | None
    status: int | None


_ANTHROPIC_BASE = "https://api.anthropic.com/v1"
_CRITIC_AUTODETECT_ORDER = (
    PROVIDER_DEEPSEEK, PROVIDER_ANTHROPIC, PROVIDER_OPENAI, PROVIDER_KIMI,
    PROVIDER_OPENROUTER, PROVIDER_MISTRAL, PROVIDER_ZAI,
)
_PROVIDER_KEYS = {
    PROVIDER_DEEPSEEK: ("DEEPSEEK_API_KEY",),
    PROVIDER_ANTHROPIC: ("ANTHROPIC_API_KEY",),
    PROVIDER_OPENAI: ("OPENAI_API_KEY",),
    PROVIDER_KIMI: ("KIMI_PLAN_MAGNOLIA_API_KEY", "KIMI_API_KEY"),
    PROVIDER_OPENROUTER: ("OPENROUTER_API_KEY",),
    PROVIDER_MISTRAL: ("MISTRAL_API_KEY",),
    PROVIDER_ZAI: ("ZHIPU_API_KEY", "ZAI_API_KEY"),
    PROVIDER_OPENCODE_GO: ("OPENCODE_GO_API_KEY", "OPENCODE_API_KEY"),
}


def _trimmed_env(name: str) -> str:
    return (os.environ.get(name) or "").strip()


def _first_critic_key(provider: str) -> str:
    return next((_trimmed_env(name) for name in _PROVIDER_KEYS[provider]
                 if _trimmed_env(name)), "")


def _normalise_base(raw: str) -> str:
    base = raw.rstrip("/")
    return base if re.search(r"/v\d+$", base) else f"{base}/v1"


def _route(provider: str, model: str, key: str, base: str) -> Route:
    schema: Literal["openai", "anthropic"] = (
        "anthropic" if provider in (PROVIDER_ANTHROPIC, PROVIDER_KIMI) else "openai"
    )
    path = "/messages" if schema == "anthropic" else "/chat/completions"
    return Route(provider, model, f"{base}{path}", key, schema)


def _memory_route() -> Route | None:
    provider, model = _resolve_call()
    if not provider or not model:
        return None
    key = _get_api_key(provider)
    if not key:
        return None
    if provider == PROVIDER_ANTHROPIC:
        raw_base = os.environ.get("ANTHROPIC_BASE_URL")
        base = _normalise_base(raw_base) if raw_base else _ANTHROPIC_BASE
    else:
        base = _get_base_url(provider)
    return _route(provider, model, key, base)


def _critic_route() -> Route | None:
    requested_model = _trimmed_env("MAGNOLIA_CRITIC_MODEL")
    explicit = _trimmed_env("MAGNOLIA_CRITIC_PROVIDER").lower()
    provider = explicit if explicit in _PROVIDER_KEYS else None
    if not provider and requested_model:
        inferred = _provider_for_model(requested_model)
        provider = inferred if inferred in _PROVIDER_KEYS else None
    if not provider:
        provider = next((name for name in _CRITIC_AUTODETECT_ORDER
                         if _first_critic_key(name)), None)
    if not provider:
        return None
    key = _trimmed_env("MAGNOLIA_CRITIC_API_KEY") or _first_critic_key(provider)
    if not key:
        return None
    base_env = "ANTHROPIC_BASE_URL" if provider == PROVIDER_ANTHROPIC else _BASE_URL_ENV[provider]
    raw_base = _trimmed_env("MAGNOLIA_CRITIC_BASE_URL") or _trimmed_env(base_env)
    if raw_base:
        base = _normalise_base(raw_base)
    elif provider == PROVIDER_ANTHROPIC:
        base = _ANTHROPIC_BASE
    else:
        base = _DEFAULT_BASE[provider]
    return _route(
        provider,
        _strip_provider_prefix(provider, requested_model or _DEFAULT_MODEL[provider]),
        key,
        base,
    )


def resolve_route(role: Literal["memory", "critic"]) -> Route | None:
    """Resolve a memory or critic provider without making a request."""
    if role == "memory":
        return _memory_route()
    if role == "critic":
        return _critic_route()
    raise ValueError(f"unknown LLM role {role!r}")


def _route_request(
    route: Route,
    system: str,
    user: str,
    max_tokens: int,
    temperature: float | None,
    json_mode: bool,
    disable_thinking: bool,
) -> tuple[dict[str, str], dict]:
    if route.schema == "anthropic":
        headers = {
            "Content-Type": "application/json",
            "x-api-key": route.key,
            "anthropic-version": "2023-06-01",
            **({"Authorization": f"Bearer {route.key}"} if route.provider == PROVIDER_KIMI else {}),
        }
        body = {
            "model": route.model, "max_tokens": max_tokens, "system": system,
            "messages": [{"role": "user", "content": user}],
        }
        if temperature is not None:
            body["temperature"] = temperature
        if disable_thinking and route.provider == PROVIDER_KIMI:
            body["thinking"] = {"type": "disabled"}
        return headers, body

    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {route.key}",
        **({
            "HTTP-Referer": "https://magnolia.local",
            "X-Title": "Magnolia",
        } if route.provider == PROVIDER_OPENROUTER else {}),
        **({
            "x-opencode-session": _OPENCODE_GO_SESSION,
        } if route.provider == PROVIDER_OPENCODE_GO else {}),
    }
    body = {
        "model": route.model, "max_tokens": max_tokens,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    }
    if temperature is not None:
        body["temperature"] = temperature
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    if disable_thinking and route.provider in (
            PROVIDER_DEEPSEEK, PROVIDER_ZAI, PROVIDER_OPENCODE_GO):
        body["thinking"] = {"type": "disabled"}
    return headers, body


def _route_response(route: Route, data: dict, status: int) -> CallResult:
    resolved_model = data.get("model")
    if route.schema == "anthropic":
        text = next((block.get("text") for block in (data.get("content") or [])
                     if block.get("type") == "text"), None)
        return CallResult(text, data.get("stop_reason"), resolved_model, None, status)
    choices = data.get("choices") or []
    if not choices:
        return CallResult(None, None, resolved_model, None, status)
    choice = choices[0]
    return CallResult(
        (choice.get("message") or {}).get("content"), choice.get("finish_reason"),
        resolved_model, None, status,
    )


_BEARER_CREDENTIAL = re.compile(r"Bearer\s+\S+")


def _scrub_route_error(text: str, key: str) -> str:
    """Redact route credentials and known secret shapes, then bound the error."""
    redacted = text.replace(key, "[REDACTED]") if key else text
    redacted = scrub_secrets(redacted)
    return _BEARER_CREDENTIAL.sub("Bearer [REDACTED]", redacted)[:300]


def call_route(
    route: Route,
    system: str,
    user: str,
    *,
    max_tokens: int,
    temperature: float | None = None,
    json_mode: bool = False,
    disable_thinking: bool = False,
) -> CallResult:
    """Call one resolved route and contain every HTTP or decoding failure."""
    status = None
    try:
        headers, body = _route_request(
            route, system, user, max_tokens, temperature, json_mode, disable_thinking,
        )
        response = httpx.post(
            route.url, headers=headers, json=body, timeout=_http_timeout(max_tokens))
        status = response.status_code
        if status < 200 or status >= 300:
            detail = str(getattr(response, "text", "")).strip()
            error = f"HTTP {status} from {route.provider}"
            if detail:
                error += f": {detail}"
            return CallResult(None, None, None, _scrub_route_error(error, route.key), status)
        return _route_response(route, response.json(), status)
    except Exception as error:  # noqa: BLE001 - public contract: never raise
        return CallResult(None, None, None, _scrub_route_error(str(error), route.key), status)


def _resolve_opencode_bin() -> str | None:
    """Locate an executable OpenCode binary for the `opencode` memory backend."""
    for env_var in ("MAGNOLIA_OPENCODE_BIN", "MAGNOLIA_OPENCODE_V2_BIN"):
        cand = (os.environ.get(env_var) or "").strip()
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    pinned = Path.home() / ".local" / "share" / "magnolia-v2" / "bin" / "opencode"
    if pinned.is_file() and os.access(pinned, os.X_OK):
        return str(pinned)
    return shutil.which("opencode")


def is_llm_available() -> bool:
    p, _ = _resolve_call()
    if p == PROVIDER_OPENCODE:
        return bool(_resolve_opencode_bin())
    if p == PROVIDER_OPENCODE_GO:
        # HTTP key first; the authenticated CLI is the documented fallback.
        return bool(_get_api_key(p) or _resolve_opencode_bin())
    p = _resolve_provider()
    return bool(p and _get_api_key(p))


def _scrub_secret(text: str, key: str | None) -> str:
    """Remove a provider key from an error string before it reaches a log."""
    if key:
        text = text.replace(key, "***")
    return text[:300]


def _record_timing(provider: str | None, model: str | None, ms: float,
                   outcome: str, resolved_model: str | None = None,
                   **extra) -> None:
    """Append one telemetry row per call_llm attempt. Best-effort: telemetry
    must never break (or slow down) the call it measures. Location mirrors the
    project-pinned convention: <MAGNOLIA_PROJECT_DIR>/.magnolia/llm-timing.jsonl.
    `model` is the requested id; `resolved_model` is the id the provider echoed
    back (None when unknown) — the pair exposes silent alias/routing swaps."""
    try:
        base = Path(os.environ.get("MAGNOLIA_PROJECT_DIR", ".")) / ".magnolia"
        base.mkdir(parents=True, exist_ok=True)
        row = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "provider": provider,
            "model": model,
            "resolved_model": resolved_model,
            "ms": round(ms),
            "outcome": outcome,   # ok | empty | no_provider | no_key | error
            **extra,
        }
        with open(base / "llm-timing.jsonl", "a") as f:
            f.write(json.dumps(row) + "\n")
    except Exception:  # noqa: BLE001
        pass


def call_llm(
    system_prompt: str,
    user_content: str,
    max_tokens: int = 2000,
    *,
    temperature: float | None = None,
    disable_thinking: bool = False,
    return_finish_reason: bool = False,
    purpose: str | None = None,
) -> str | None | tuple[str | None, str | None]:
    """Call the resolved LLM provider. Returns text on success or None on
    any failure (no provider configured, missing key, network error,
    malformed response). NEVER raises.

    With ``return_finish_reason=True`` returns ``(text, finish_reason)`` so a
    caller (e.g. the handover merge) can tell a complete answer from one cut
    off at ``max_tokens`` (``finish_reason == "length"``). On any failure the
    tuple is ``(None, None)``.

    `temperature` (when set) and `disable_thinking` (DeepSeek reasoning models —
    sends `thinking: {"type": "disabled"}`) make a call deterministic and stop a
    reasoning model from spending its output budget on reasoning_content. Kimi
    always sends thinking-disabled (see _call_kimi), so the flag is a no-op there.

    Every attempt appends a timing row (see _record_timing), including the
    provider-echoed `resolved_model`, so slow, silently failing, or silently
    re-routed calls are decomposable after the fact instead of invisible."""
    provider, model = _resolve_call()
    if not provider:
        _record_timing(None, None, 0, "no_provider", purpose=purpose)
        return (None, None) if return_finish_reason else None
    if provider == PROVIDER_OPENCODE:
        t0 = time.monotonic()
        try:
            out, finish, resolved = _call_opencode(model, system_prompt, user_content)
            _record_timing(provider, model, (time.monotonic() - t0) * 1000,
                           "ok" if out else "empty", resolved_model=resolved,
                           chars=len(out) if out else 0, finish_reason=finish,
                           purpose=purpose, max_tokens=max_tokens,
                           prompt_chars=len(user_content))
            return (out, finish) if return_finish_reason else out
        except Exception as e:  # noqa: BLE001 - contract: never raise
            _record_timing(provider, model, (time.monotonic() - t0) * 1000, "error",
                           error=type(e).__name__,
                           error_detail=_scrub_secret(f"{type(e).__name__}: {e}", None),
                           purpose=purpose, max_tokens=max_tokens,
                           prompt_chars=len(user_content))
            return (None, None) if return_finish_reason else None
    if provider == PROVIDER_OPENCODE_GO:
        key = _get_api_key(provider)
        if key:
            t0 = time.monotonic()
            meta: dict = {}
            try:
                out, finish, resolved = _call_openai_compat(
                    provider, key, model, system_prompt, user_content, max_tokens,
                    temperature, disable_thinking, meta=meta)
                _record_timing(provider, model, (time.monotonic() - t0) * 1000,
                               "ok" if out else "empty", resolved_model=resolved,
                               chars=len(out) if out else 0, finish_reason=finish,
                               purpose=purpose, max_tokens=max_tokens,
                               prompt_chars=len(user_content), **meta)
                return (out, finish) if return_finish_reason else out
            except Exception as e:  # noqa: BLE001 - contract: never raise
                _record_timing(provider, model, (time.monotonic() - t0) * 1000, "error",
                               error=type(e).__name__,
                               error_detail=_scrub_secret(f"{type(e).__name__}: {e}", key),
                               purpose=purpose, max_tokens=max_tokens,
                               prompt_chars=len(user_content), **meta)
                return (None, None) if return_finish_reason else None
        # No Go key: fall back to the authenticated CLI with the prefixed id.
        cli_model = model if model.startswith("opencode-go/") else f"opencode-go/{model}"
        t0 = time.monotonic()
        try:
            out, finish, resolved = _call_opencode(cli_model, system_prompt, user_content)
            _record_timing(provider, model, (time.monotonic() - t0) * 1000,
                           "ok" if out else "empty", resolved_model=resolved,
                           chars=len(out) if out else 0, finish_reason=finish,
                           purpose=purpose, fallback="cli", max_tokens=max_tokens,
                           prompt_chars=len(user_content))
            return (out, finish) if return_finish_reason else out
        except Exception as e:  # noqa: BLE001 - contract: never raise
            _record_timing(provider, model, (time.monotonic() - t0) * 1000, "error",
                           error=type(e).__name__,
                           error_detail=_scrub_secret(f"{type(e).__name__}: {e}", None),
                           purpose=purpose, fallback="cli", max_tokens=max_tokens,
                           prompt_chars=len(user_content))
            return (None, None) if return_finish_reason else None
    key = _get_api_key(provider)
    if not key:
        _record_timing(provider, None, 0, "no_key", purpose=purpose)
        return (None, None) if return_finish_reason else None
    t0 = time.monotonic()
    try:
        if provider == PROVIDER_ANTHROPIC:
            out, finish, resolved = _call_anthropic(
                key, model, system_prompt, user_content, max_tokens, temperature)
        elif provider == PROVIDER_KIMI:
            out, finish, resolved = _call_kimi(
                key, model, system_prompt, user_content, max_tokens, temperature)
        else:
            out, finish, resolved = _call_openai_compat(
                provider, key, model, system_prompt, user_content, max_tokens,
                temperature, disable_thinking)
        _record_timing(provider, model, (time.monotonic() - t0) * 1000,
                       "ok" if out else "empty", resolved_model=resolved,
                       chars=len(out) if out else 0, finish_reason=finish,
                       purpose=purpose, max_tokens=max_tokens,
                       prompt_chars=len(user_content))
        return (out, finish) if return_finish_reason else out
    except Exception as e:  # noqa: BLE001 - contract: never raise
        _record_timing(provider, model, (time.monotonic() - t0) * 1000, "error",
                       error=type(e).__name__,
                       error_detail=_scrub_secret(f"{type(e).__name__}: {e}", key),
                       purpose=purpose, max_tokens=max_tokens,
                       prompt_chars=len(user_content))
        return (None, None) if return_finish_reason else None


def _parse_opencode_json_output(raw: str) -> tuple[str | None, str | None]:
    """Extract final assistant text from `opencode run --format json` JSONL.

    Falls back to stripped plain stdout when the output is not JSONL.
    """
    texts: dict[str, list[str]] = {}
    order: list[str] = []
    saw_json = False
    finish_reason: str | None = None
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        saw_json = True
        part = event.get("part")
        if not isinstance(part, dict):
            continue
        ptype = part.get("type")
        if ptype == "text":
            body = part.get("text")
            if isinstance(body, str) and body:
                mid = str(part.get("messageID") or "_")
                if mid not in texts:
                    order.append(mid)
                    texts[mid] = []
                texts[mid].append(body)
        elif ptype == "step-finish":
            reason = part.get("reason")
            if isinstance(reason, str):
                finish_reason = reason
    if order:
        return "".join(texts[order[-1]]).strip() or None, finish_reason
    if saw_json:
        return None, finish_reason
    plain = raw.strip()
    return (plain or None), None


def _call_opencode(
    model: str | None, system_prompt: str, user_content: str,
) -> tuple[str | None, str | None, str | None]:
    """Delegate a background memory call to the user's authenticated OpenCode
    CLI inside an isolated temp directory with MCP servers and tools disabled.

    Never reads or copies vendor OAuth tokens; OpenCode itself handles auth.
    """
    oc_bin = _resolve_opencode_bin()
    if not oc_bin:
        return None, None, None
    timeout_s = int(os.environ.get("MAGNOLIA_OPENCODE_LLM_TIMEOUT", "120"))
    prompt = (
        f"System instructions:\n{system_prompt}\n\n"
        f"User input:\n{user_content}\n\n"
        "Respond directly with the answer only. Do not call any tools."
    )
    with tempfile.TemporaryDirectory(prefix="magnolia-mem-oc-") as tmp:
        env = dict(os.environ)
        env["PWD"] = tmp
        env["OPENCODE_DB"] = os.path.join(tmp, "opencode-mem.db")
        env["OPENCODE_CONFIG_CONTENT"] = json.dumps({
            "mcp": {"servers": {}},
            "permissions": [{"action": "*", "resource": "*", "effect": "deny"}],
        })
        argv = [oc_bin, "run", "--format", "json", "--standalone"]
        if model:
            argv.extend(["--model", model])
        argv.append(prompt)
        proc = subprocess.run(
            argv,
            cwd=tmp,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
        if proc.returncode != 0 and "--standalone" in (proc.stderr or ""):
            # OpenCode v1 fallback (no --standalone flag).
            argv_v1 = [a for a in argv if a != "--standalone"]
            proc = subprocess.run(
                argv_v1,
                cwd=tmp,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=timeout_s,
                check=False,
            )
        if proc.returncode != 0:
            return None, None, model
        text, finish = _parse_opencode_json_output(proc.stdout or "")
        return text, finish, model


def _call_anthropic(
    key: str, model: str, system_prompt: str, user_content: str, max_tokens: int,
    temperature: float | None = None,
) -> tuple[str | None, str | None, str | None]:
    from anthropic import Anthropic
    client = Anthropic(api_key=key)
    kwargs: dict = {
        "model": model,
        "max_tokens": max_tokens,
        "system": system_prompt,
        "messages": [{"role": "user", "content": user_content}],
    }
    if temperature is not None:
        kwargs["temperature"] = temperature
    resp = client.messages.create(**kwargs)
    resolved = getattr(resp, "model", None)
    if not resp.content:
        return None, resp.stop_reason, resolved
    return resp.content[0].text, resp.stop_reason, resolved


def _call_kimi(
    key: str, model: str, system_prompt: str, user_content: str, max_tokens: int,
    temperature: float | None = None,
) -> tuple[str | None, str | None, str | None]:
    """Kimi-for-Coding speaks the Anthropic Messages schema (models.dev lists its
    sdk as @ai-sdk/anthropic). Plain httpx, mirroring _call_openai_compat, so no
    Anthropic-SDK base_url semantics sneak in. Sends both auth header styles —
    the endpoint accepts x-api-key (ai-sdk) or Bearer (Claude Code integrations).

    Thinking is always disabled: K3 thinks by default and callers are all memory
    busywork (extraction/classification/summaries) with max_tokens as small as
    300 — default thinking can eat the whole budget and return no text block
    (call_llm then surfaces None and callers fall back to heuristics)."""
    url = f"{_get_base_url(PROVIDER_KIMI)}/messages"
    body: dict = {
        "model": model,
        "max_tokens": max_tokens,
        "system": system_prompt,
        "messages": [{"role": "user", "content": user_content}],
        "thinking": {"type": "disabled"},
    }
    if temperature is not None:
        body["temperature"] = temperature
    resp = httpx.post(
        url,
        headers={
            "x-api-key": key,
            "Authorization": f"Bearer {key}",
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        },
        json=body,
        timeout=60,
    )
    resp.raise_for_status()
    data = resp.json()
    resolved = data.get("model")
    # Thinking models may lead with a non-text block; take the first text block.
    for block in data.get("content") or []:
        if block.get("type") == "text":
            return block.get("text"), data.get("stop_reason"), resolved
    return None, data.get("stop_reason"), resolved


def _call_openai_compat(
    provider: str, key: str, model: str, system_prompt: str, user_content: str, max_tokens: int,
    temperature: float | None = None, disable_thinking: bool = False,
    meta: dict | None = None,
) -> tuple[str | None, str | None, str | None]:
    """DeepSeek, OpenAI, OpenRouter, Mistral, Z.ai and OpenCode Go all use the
    OpenAI chat completions schema."""
    url = f"{_get_base_url(provider)}/chat/completions"
    body: dict = {
        "model": model,
        "max_tokens": max_tokens,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ],
    }
    if temperature is not None:
        body["temperature"] = temperature
    # Reasoning models (DeepSeek v4 flash/pro, GLM, OpenCode Go) can spend their
    # whole budget on reasoning_content and then return empty content. DeepSeek,
    # Z.ai (GLM) and the Go endpoint accept the thinking-disabled switch; OpenAI
    # proper defines no such field, so the allowlist avoids 400s there.
    _disable_base = _get_base_url(provider)
    if disable_thinking and (provider in (PROVIDER_DEEPSEEK, PROVIDER_ZAI, PROVIDER_OPENCODE_GO)
                             or "z.ai" in _disable_base or "bigmodel" in _disable_base):
        body["thinking"] = {"type": "disabled"}
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }
    if provider == PROVIDER_OPENCODE_GO:
        # The Go endpoint requires this header; any UUID is accepted.
        headers["x-opencode-session"] = _OPENCODE_GO_SESSION
    if provider == PROVIDER_OPENROUTER:
        headers["HTTP-Referer"] = os.environ.get(
            "OPENROUTER_REFERER", "https://magnolia.local"
        )
        headers["X-Title"] = os.environ.get("OPENROUTER_TITLE", "Magnolia")
    resp = httpx.post(
        url,
        headers=headers,
        json=body,
        timeout=_http_timeout(max_tokens),
    )
    if meta is not None:
        status_code = getattr(resp, "status_code", None)
        if isinstance(status_code, int):
            meta["status"] = status_code
    if isinstance(getattr(resp, "status_code", None), int) and resp.status_code >= 400:
        # Include the provider's error body: a bare "429" hides whether the
        # cause is rate, quota or request size (2026-12-08 handover 429s).
        detail = str(getattr(resp, "text", "") or "")[:400]
        raise RuntimeError(_scrub_secret(
            f"HTTP {resp.status_code}: {detail}", key))
    resp.raise_for_status()
    data = resp.json()
    resolved = data.get("model")
    choices = data.get("choices") or []
    if meta is not None:
        meta["usage"] = data.get("usage")
    if not choices:
        return None, None, resolved
    choice = choices[0]
    msg = choice.get("message") or {}
    if meta is not None:
        # Surface reasoning-only replies: completion tokens were spent, but
        # the visible content is empty.
        meta["content_chars"] = len(msg.get("content") or "")
    return (msg.get("content") or None), choice.get("finish_reason"), resolved


def call_llm_json(
    system_prompt: str,
    user_content: str,
    max_tokens: int = 2000,
    *,
    temperature: float | None = None,
    disable_thinking: bool = False,
    return_finish_reason: bool = False,
    purpose: str | None = None,
) -> dict | list | None | tuple[dict | list | None, str | None]:
    """Call LLM and parse JSON from the response. Strips a single
    ```json fenced block if present. Returns None on parse failure.

    With ``return_finish_reason=True`` returns ``(result, finish_reason)``
    so the caller can tell a complete answer from one cut off at
    ``max_tokens`` (``finish_reason == "length"``) — a clipped response may
    still parse by luck, so the caller decides whether to trust it."""
    text, finish = call_llm(system_prompt, user_content, max_tokens,
                            temperature=temperature, disable_thinking=disable_thinking,
                            return_finish_reason=True, purpose=purpose)
    if not text:
        return (None, finish) if return_finish_reason else None
    m = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
    if m:
        text = m.group(1)
    try:
        result = json.loads(text.strip())
    except json.JSONDecodeError:
        result = None
    return (result, finish) if return_finish_reason else result
