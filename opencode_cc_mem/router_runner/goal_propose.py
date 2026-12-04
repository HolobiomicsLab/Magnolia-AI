"""G2: the goal proposer and evaluator (plan G2).

The proposer and the evaluator are LLM calls behind strict JSON schemas. They
run under the read-only agent ``project-reader``: they read, they propose, they
never edit, run a job, or approve. The driver keeps the gate: it triages every
proposal against the goal scope, the project paths and the remaining budget
before any Work Item exists.

The model call is injectable (``runner``). The tests use a fake runner, so no
quota is spent. The real runner calls ``opencode run`` and reads the usage
events when the CLI prints them.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Mapping

from campaign_runner.child_env import opencode_env
from campaign_runner.workers import parse_run_events

from router_runner.goal_driver import (
    AdapterError,
    Evaluation,
    Proposal,
    Usage,
)
from router_runner.goal_schema import Goal, GoalError

READ_ONLY_AGENT = "project-reader"
DEFAULT_MODEL = "opencode-go/deepseek-v4.1-flash"
DEFAULT_TIMEOUT_SECONDS = 300
MEMORY_CHARS = 6000
MEMORY_ENTRIES = 8
RECORD_LIMIT = 3
RECORD_CHARS = 2500
LOG_CHARS = 2500
PROPOSAL_KEYS = frozenset({"kind", "request"})
EVALUATION_KEYS = frozenset({"summary"})
PILOT_KIND = "bounded_change"

Runner = Callable[[str, str, str, float], tuple[str, Usage]]

PROPOSAL_SYSTEM_PROMPT = (
    "You are the proposer in a goal loop. You are read-only. You cannot edit "
    "files, run jobs, or approve. A human approves the make and the apply of "
    "every round. Return exactly one JSON object and no other text.\n"
    "The object has exactly two keys:\n"
    '  "kind": "bounded_change"\n'
    '  "request": an object with "title", "request", "targets", "read_only", '
    '"verify" and "budget".\n'
    '"budget" has "max_tokens", "max_wall_minutes" and "max_cost_usd".\n'
    "Rules: every target is an existing file inside the allowed set. Never "
    "target tests, tools, .magnolia, inbox, agent.json, opencode.json or "
    'GOAL.md. Never propose a new file. "verify" is an argv array with no '
    "shell syntax.\n"
    '"verify" runs in a temporary copy that holds only the target files, so it '
    "cannot run the project's tests. Use a syntax check of the target, for "
    'example ["python", "-m", "py_compile", "src/app.py"]. Never use "-c": a '
    "-c script with a semicolon or a newline is refused. The goal test "
    "verifies the real project after the apply.\n"
    '"read_only" is a list of concrete existing files or directories, never a '
    'glob: write "tests/test_textstats.py", not "tests/**".\n'
    "A change job needs room to read files and edit: use max_tokens 100000, "
    "max_wall_minutes 20 and max_cost_usd 0.2 unless you have a strong reason "
    "to ask for less. Keep the job budget inside the remaining goal budget."
)

EVALUATION_SYSTEM_PROMPT = (
    "You are the evaluator in a goal loop. The goal test and the score decide "
    "success; your summary is advisory and cannot change them. Return exactly "
    "one JSON object and no other text.\n"
    'The object has exactly one key: "summary", a short text (2 sentences '
    "maximum) that says whether the last round moved the score and what to try "
    "next. Do not claim a result the numbers do not show."
)


# --------------------------------------------------------------------------
# Read-only memory


def memory_entries(
    project: Path,
    *,
    limit: int = MEMORY_CHARS,
    entries: int = MEMORY_ENTRIES,
) -> str:
    """The newest `.magnolia/entries/` notes, as text for the prompt.

    Read-only: the files are opened for reading only and nothing is written
    back. An absent directory gives an empty string.
    """

    directory = Path(project) / ".magnolia" / "entries"
    if not directory.is_dir():
        return ""
    files = sorted(directory.glob("*.md"))
    if not files:
        return ""
    blocks: list[str] = []
    used = 0
    for path in reversed(files[-entries:]):
        if path.is_symlink():
            # A symlink could pull a file from outside the project into the
            # prompt; only real entry files are read.
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        title, body = _split_entry(text, path.stem)
        block = f"- {title}\n  {body}"
        if used + len(block) > limit:
            break
        blocks.append(block)
        used += len(block)
    return "\n".join(blocks)


def _split_entry(text: str, fallback: str) -> tuple[str, str]:
    title = ""
    body = text.strip()
    if body.startswith("---"):
        parts = body.split("---", 2)
        if len(parts) >= 3:
            for line in parts[1].splitlines():
                if line.strip().startswith("title:"):
                    title = line.split(":", 1)[1].strip().strip("\"'")
                    break
            body = parts[2].strip()
    if not title:
        for line in body.splitlines():
            if line.startswith("# "):
                title = line[2:].strip()
                break
    body = " ".join(body.split())
    if len(body) > 400:
        body = body[:397] + "..."
    return (title or fallback), body


# --------------------------------------------------------------------------
# Prompts


def render_proposal_prompt(
    goal: Goal,
    state: Mapping[str, Any],
    records: list[Mapping[str, Any]],
    memory: str = "",
    logs: str = "",
) -> str:
    """The full proposer prompt. Deterministic: same inputs, same text."""

    used = state.get("budget_used") or {}
    remaining_tokens = goal.budget.max_tokens - int(used.get("tokens", 0))
    remaining_wall = goal.budget.max_wall_minutes - float(used.get("wall_minutes", 0.0))
    remaining_cost = goal.budget.max_cost_usd - float(used.get("cost_usd", 0.0))
    metric = goal.goal_test.metric
    if metric is None:
        metric_line = "metric: none (the goal-test exit code decides)"
    else:
        metric_line = (
            f"metric: {metric.name}; direction: {metric.direction}; "
            f"target: {metric.target}"
        )
    parts = [
        PROPOSAL_SYSTEM_PROMPT,
        "",
        "GOAL",
        goal.goal,
        "",
        "ROUND",
        f"round {state.get('round')} of at most {goal.budget.max_rounds}; "
        f"best score {state.get('best_score')}; "
        f"best round {state.get('best_round')}; "
        f"files at best {state.get('files_at_best')}; "
        f"phase {state.get('phase')}",
        "",
        "ALLOWED TARGETS (existing files you may edit)",
        "\n".join(f"- {item}" for item in goal.targets),
        "",
        "GOAL READ-ONLY GLOBS (scope only; the request must name concrete files)",
        "\n".join(f"- {item}" for item in goal.read_only) or "- none",
        "",
        "FORBIDDEN",
        "\n".join(f"- {item}" for item in goal.forbid) or "- none",
        "",
        "GOAL TEST",
        f"command: {' '.join(goal.goal_test.argv)}",
        metric_line,
        "",
        "CHANGE CHECK (the request's verify)",
        "It runs in a temporary copy that holds only the target files. It cannot "
        "run the project's tests; the goal test does that after the apply.",
        f'example: ["python", "-m", "py_compile", "{goal.targets[0] if goal.targets else "src/app.py"}"]',
    ]
    goal_test = state.get("goal_test") or {}
    if goal_test:
        parts += [
            f"last exit {goal_test.get('exit')}; "
            f"attempts {goal_test.get('attempts')}",
        ]
    parts += [
        "",
        "REMAINING BUDGET",
        f"goal caps: tokens {goal.budget.max_tokens}, "
        f"wall minutes {goal.budget.max_wall_minutes}, "
        f"cost usd {goal.budget.max_cost_usd}",
        f"remaining: tokens {max(0, remaining_tokens)}; "
        f"wall minutes {max(0.0, remaining_wall):.1f}; "
        f"cost usd {max(0.0, remaining_cost):.3f}",
    ]
    recent = _recent_records(records)
    if recent:
        parts += ["", "PREVIOUS ROUNDS (oldest first)", recent]
    if logs:
        parts += ["", "LATEST GOAL-TEST OUTPUT (tail)", logs]
    if memory:
        parts += [
            "",
            "PROJECT MEMORY (read-only entries; background only)",
            memory,
        ]
    parts += [
        "",
        "OUTPUT",
        'One JSON object with exactly the keys "kind" and "request". '
        "No prose, no code fence.",
    ]
    return "\n".join(parts)


def render_evaluation_prompt(
    goal: Goal,
    state: Mapping[str, Any],
    result: Mapping[str, Any],
) -> str:
    """The evaluator prompt. It sees the numbers; it cannot change them."""

    metric = result.get("metric")
    parts = [
        EVALUATION_SYSTEM_PROMPT,
        "",
        "GOAL",
        goal.goal,
        "",
        "LAST ROUND",
        f"round {state.get('round')}; best score {state.get('best_score')}",
        f"goal test exit {result.get('exit')}; attempts {result.get('attempts')}",
        "score: "
        + (
            json.dumps(metric, sort_keys=True)
            if isinstance(metric, Mapping)
            else "none"
        ),
        "",
        "OUTPUT",
        'One JSON object with exactly the key "summary". No prose.',
    ]
    return "\n".join(parts)


def latest_goal_test_output(
    store_root: str | Path | None,
    state: Mapping[str, Any],
    *,
    limit: int = LOG_CHARS,
) -> str:
    """A bounded tail of the latest goal-test stdout and stderr logs.

    Round 1's proposer cannot run the tests and cannot read `.magnolia/**`, so
    the failure output is its only view of what broke.
    """

    if store_root is None:
        return ""
    root = Path(store_root)
    goal_test = state.get("goal_test") or {}
    blocks: list[str] = []
    for key in ("stdout", "stderr"):
        relative = goal_test.get(key)
        if not isinstance(relative, str) or not relative:
            continue
        path = (root / relative).resolve()
        try:
            path.relative_to(root.resolve())
        except ValueError:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        if not text:
            continue
        if len(text) > limit:
            text = "..." + text[-limit:]
        blocks.append(f"[{key}]\n{text}")
    return "\n".join(blocks)


def _recent_records(records: list[Mapping[str, Any]]) -> str:
    if not records:
        return ""
    lines: list[str] = []
    for record in records[-RECORD_LIMIT:]:
        line = json.dumps(record, sort_keys=True, separators=(",", ":"))
        if len(line) > RECORD_CHARS:
            line = line[: RECORD_CHARS - 3] + "..."
        lines.append(line)
    return "\n".join(lines)


# --------------------------------------------------------------------------
# Strict parsing


def parse_proposal(text: str) -> Mapping[str, Any]:
    """One JSON object with exactly ``kind`` and ``request``."""

    value = _extract_json(text)
    if not isinstance(value, Mapping):
        raise GoalError("the proposal must be a JSON object")
    unknown = sorted(set(value) - PROPOSAL_KEYS)
    if unknown:
        raise GoalError("the proposal has unknown field(s): " + ", ".join(unknown))
    missing = sorted(PROPOSAL_KEYS - set(value))
    if missing:
        raise GoalError("the proposal is missing field(s): " + ", ".join(missing))
    kind = value.get("kind")
    if not isinstance(kind, str) or not kind.strip():
        raise GoalError("proposal.kind must be a non-empty string")
    if not isinstance(value.get("request"), Mapping):
        raise GoalError("proposal.request must be a JSON object")
    return value


def parse_evaluation(text: str) -> str:
    """One JSON object with exactly ``summary``; returns the summary text."""

    value = _extract_json(text)
    if not isinstance(value, Mapping):
        raise GoalError("the evaluation must be a JSON object")
    unknown = sorted(set(value) - EVALUATION_KEYS)
    if unknown:
        raise GoalError("the evaluation has unknown field(s): " + ", ".join(unknown))
    summary = value.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        raise GoalError("evaluation.summary must be a non-empty string")
    return summary.strip()


def _extract_json(text: str) -> Any:
    if not isinstance(text, str) or not text.strip():
        raise GoalError("the model returned no text")
    body = text.strip()
    if body.startswith("```"):
        body = body.split("\n", 1)[1] if "\n" in body else body
        if body.endswith("```"):
            body = body[:-3]
    start = body.find("{")
    if start < 0:
        raise GoalError("the model returned no JSON object")
    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(body)):
        char = body[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(body[start : index + 1])
                except json.JSONDecodeError as exc:
                    raise GoalError(f"the model returned invalid JSON: {exc}") from exc
    raise GoalError("the model returned an incomplete JSON object")


# --------------------------------------------------------------------------
# Model runner


def run_read_only_agent(
    project: Path,
    model: str,
    agent: str,
    prompt: str,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> tuple[str, Usage]:
    """One headless read-only run. Returns the text and the measured usage."""

    if agent != READ_ONLY_AGENT:
        raise GoalError(f"the agent must be {READ_ONLY_AGENT}")
    binary = os.environ.get(
        "MAGNOLIA_OPENCODE_V2_BIN",
        os.path.expanduser("~/.local/share/magnolia-v2/bin/opencode"),
    )
    database = os.environ.get(
        "OPENCODE_DB", os.path.expanduser("~/.local/share/opencode/opencode-v2.db")
    )
    started = time.monotonic()
    try:
        project_config = (project / "opencode.json").read_text(encoding="utf-8")
    except OSError:
        project_config = None
    # --standalone gives this one-shot call its own private server (see
    # evaluator.py); without it a shared background service may keep the
    # first caller's environment.
    completed = subprocess.run(
        [
            binary,
            "--standalone",
            "run",
            "--model",
            model,
            "--agent",
            agent,
            "--format",
            "json",
            prompt,
        ],
        cwd=str(project),
        env={
            **opencode_env(config=project_config, models=[model]),
            "OPENCODE_DB": database,
        },
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    elapsed = round((time.monotonic() - started) / 60.0, 6)
    if completed.returncode != 0:
        raise GoalError(
            f"the {agent} run failed with exit {completed.returncode}: "
            f"{(completed.stderr or '').strip()[:400]}"
        )
    text, usage = read_run_events(completed.stdout)
    return text, Usage(
        tokens=usage.tokens,
        cost_usd=usage.cost_usd,
        wall_minutes=elapsed,
    )


def read_run_events(stdout: str) -> tuple[str, Usage]:
    """The final text and the summed usage from one `--format json` stream.

    The parser is `campaign_runner.workers.parse_run_events`, the one the
    campaign worker already uses; a second parser would drift. A run that
    reports an error fails closed. A run that returns text without any usage
    event also fails closed: a silent zero would let a token or dollar cap
    stop firing while the wall clock keeps spending.
    """

    parsed = parse_run_events(stdout or "")
    if parsed.errors:
        error = parsed.errors[-1]
        message = error.get("message") or json.dumps(error, sort_keys=True)
        raise GoalError(f"the run reported an error: {message}")
    text = parsed.final_text.strip()
    tokens = int(
        sum(
            float(parsed.usage.get(key, 0.0))
            for key in (
                "input_tokens",
                "output_tokens",
                "reasoning_tokens",
                "cache_read_tokens",
                "cache_write_tokens",
            )
        )
    )
    cost = float(parsed.usage.get("cost_usd", 0.0))
    if text and tokens == 0:
        raise GoalError(
            "the run returned text with no usage events; "
            "the budget cannot be checked"
        )
    return text, Usage(tokens=tokens, cost_usd=cost)


def _store_root(project: Path) -> Path | None:
    """The goal store of the current run, from `MAGNOLIA_GOAL_ID`.

    The driver CLI sets the variable before it loads the adapters. Without it
    the prompt simply carries no goal-test log excerpt.
    """

    goal_id = os.environ.get("MAGNOLIA_GOAL_ID", "").strip()
    if not goal_id:
        return None
    root = Path(project) / ".magnolia" / "goals" / goal_id
    return root if root.is_dir() else None


# --------------------------------------------------------------------------
# Adapters


class GoalProposer:
    """ProposalAdapter: prompt, call, strict parse. It cannot change state."""

    def __init__(
        self,
        project: str | Path,
        *,
        model: str | None = None,
        agent: str = READ_ONLY_AGENT,
        runner: Runner | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        store_root: str | Path | None = None,
    ):
        if agent != READ_ONLY_AGENT:
            raise GoalError(f"the proposer agent must be {READ_ONLY_AGENT}")
        self.project = Path(project)
        self.model = model
        self.agent = agent
        self.runner = runner or run_read_only_agent
        self.timeout = timeout
        self.store_root = (
            Path(store_root) if store_root is not None else _store_root(self.project)
        )

    def propose(
        self,
        goal: Goal,
        state: Mapping[str, Any],
        records: list[Mapping[str, Any]],
    ) -> Proposal:
        prompt = render_proposal_prompt(
            goal,
            state,
            records,
            memory_entries(self.project),
            latest_goal_test_output(self.store_root, state),
        )
        text, usage = self.runner(
            self.project,
            self.model or goal.proposer.model,
            self.agent,
            prompt,
            self.timeout,
        )
        try:
            request = parse_proposal(text)
        except GoalError as exc:
            # The tokens were spent; carry them so the driver charges them.
            raise AdapterError(str(exc), usage) from exc
        return Proposal(request=request, usage=usage)


class GoalEvaluator:
    """The advisory evaluation. The driver keeps the score and the exit code."""

    def __init__(
        self,
        project: str | Path,
        *,
        model: str | None = None,
        agent: str = READ_ONLY_AGENT,
        runner: Runner | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
    ):
        if agent != READ_ONLY_AGENT:
            raise GoalError(f"the evaluator agent must be {READ_ONLY_AGENT}")
        self.project = Path(project)
        self.model = model
        self.agent = agent
        self.runner = runner or run_read_only_agent
        self.timeout = timeout

    def evaluate(
        self,
        goal: Goal,
        state: Mapping[str, Any],
        result: Mapping[str, Any],
    ) -> Evaluation:
        prompt = render_evaluation_prompt(goal, state, result)
        text, usage = self.runner(
            self.project,
            self.model or goal.evaluator.model,
            self.agent,
            prompt,
            self.timeout,
        )
        try:
            summary = parse_evaluation(text)
        except GoalError as exc:
            raise AdapterError(str(exc), usage) from exc
        return Evaluation(summary=summary, usage=usage)


def build_proposer(project: str | Path) -> GoalProposer:
    return GoalProposer(project)


def build_evaluator(project: str | Path) -> GoalEvaluator:
    return GoalEvaluator(project)
