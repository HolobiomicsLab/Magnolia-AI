"""G2: the proposer, the evaluator and the triage rules."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

from router_runner.goal_driver import (
    AdapterError,
    Approval,
    Evaluation,
    GoalDriver,
    JobStatus,
    Proposal,
    Usage,
)
from router_runner.goal_propose import (
    GoalEvaluator,
    GoalProposer,
    latest_goal_test_output,
    memory_entries,
    parse_evaluation,
    parse_proposal,
    read_run_events,
    render_proposal_prompt,
)
from router_runner.goal_schema import TERMINAL_PHASES, GoalError, load_goal
from router_runner.testing.scratch_project import make_scratch_project

GOAL_TEST = """\
import importlib.util
from pathlib import Path

path = Path(__file__).resolve().parent.parent / "src" / "app.py"
spec = importlib.util.spec_from_file_location("app", path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
raise SystemExit(0 if module.VALUE == 0 else 1)
"""

SCORE = """\
import importlib.util
from pathlib import Path

path = Path(__file__).resolve().parent.parent / "src" / "app.py"
spec = importlib.util.spec_from_file_location("app", path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
print(module.VALUE)
"""


def _project(tmp_path, value=3):
    return make_scratch_project(
        tmp_path,
        "pilot",
        {
            "src/app.py": f"VALUE = {value}\n",
            "other.py": "OTHER = 1\n",
            "tests/goal_test.py": GOAL_TEST,
            "tools/goal_score.py": SCORE,
        },
    )


def _goal(**overrides):
    value = {
        "schema": 1,
        "goal": "drive the score to zero",
        "allowed": {
            "targets": ["src/app.py"],
            "read_only": ["tests/**", "tools/**"],
            "forbid": [
                "agent.json",
                "opencode.json",
                "GOAL.md",
                ".magnolia/**",
                "inbox/**",
                "tests/**",
                "tools/**",
            ],
        },
        "goal_test": {
            "argv": [sys.executable, "tests/goal_test.py"],
            "timeout_seconds": 30,
            "score_argv": [sys.executable, "tools/goal_score.py"],
            "metric": {"name": "score", "direction": "min", "target": 0},
        },
        "goal_test_files": ["tests/**", "tools/goal_score.py"],
        "budget": {
            "max_rounds": 6,
            "max_tokens": 200_000,
            "max_cost_usd": 0.5,
            "max_wall_minutes": 120,
            "max_jobs": 18,
        },
        "proposer": {
            "model": "opencode-go/deepseek-v4.1-flash",
            "agent": "project-reader",
        },
        "evaluator": {
            "model": "opencode-go/deepseek-v4.1-flash",
            "agent": "project-reader",
        },
        "approval": "per_round",
        "kill": {
            "no_progress_rounds": 3,
            "repeated_failures": 2,
            "goal_test_failures": 2,
        },
    }
    for key, override in overrides.items():
        value[key] = override
    return value


def _request(**overrides):
    value = {
        "title": "fix app",
        "request": "set VALUE to the next score",
        "targets": ["src/app.py"],
        "read_only": ["tests/goal_test.py", "tools/goal_score.py"],
        "verify": [sys.executable, "-m", "pytest", "-q"],
        "budget": {"max_tokens": 50_000, "max_wall_minutes": 20, "max_cost_usd": 0.2},
    }
    value.update(overrides)
    return value


def _proposal(**overrides):
    return {"kind": "bounded_change", "request": _request(**overrides)}


class FakeProposer:
    def __init__(self, proposal=None):
        self.proposal = proposal or _proposal()
        self.calls = 0

    def propose(self, goal, state, records):
        self.calls += 1
        return Proposal(self.proposal)

    def evaluate(self, goal, state, result):
        return Evaluation(summary="no change yet")


class AutoBackend:
    """Completes every job at once and writes the apply score to app.py."""

    def __init__(self, project, scores=(0,)):
        self.project = Path(project)
        self.scores = list(scores)
        self.approvals: dict[tuple[int, str], Approval] = {}
        self.before: dict[str, str] = {}
        self.counter = 0

    def _new(self, step, round_no):
        key = (round_no, step)
        if key in self.approvals:
            return self.approvals[key]
        self.counter += 1
        approval = Approval(
            f"wi_{self.counter}", f"nonce{self.counter}", f"hash{self.counter}", step
        )
        self.approvals[key] = approval
        return approval

    def create_make(self, goal, proposal, round_no):
        return self._new("make", round_no)

    def create_apply(self, goal, make, patch_sha256, round_no):
        return self._new("apply", round_no)

    def create_rollback(self, goal, apply, round_no):
        return self._new("rollback", round_no)

    def start(self, work_item):
        approval = next(a for a in self.approvals.values() if a.work_item == work_item)
        path = self.project / "src" / "app.py"
        if approval.step == "apply":
            self.before[work_item] = path.read_text(encoding="utf-8")
            score = self.scores.pop(0) if self.scores else None
            if score is not None:
                path.write_text(f"VALUE = {score}\n", encoding="utf-8")
        elif approval.step == "rollback":
            applied = [a for a in self.approvals.values() if a.step == "apply"][-1]
            path.write_text(self.before[applied.work_item], encoding="utf-8")

    def status(self, work_item):
        return JobStatus("completed", "completed")

    def stop(self, work_item):
        return None

    def usage(self, work_item):
        return Usage()


def _driver(tmp_path, *, proposer=None, backend=None, evaluator=None, scores=(0,)):
    project = _project(tmp_path)
    goal_file = project / "goal.json"
    goal_file.write_text(json.dumps(_goal()), encoding="utf-8")
    proposer = proposer or FakeProposer()
    backend = backend or AutoBackend(project, scores)
    driver = GoalDriver.create(
        project,
        "pilot",
        goal_file,
        proposer=proposer,
        evaluator=evaluator,
        backend=backend,
    )
    return driver, project


def _to_proposed(driver):
    for _ in range(20):
        if driver.step() == "proposed":
            return driver.store.load_state()
    raise AssertionError("the driver did not reach proposed")


def _approve_and_run(driver, stop_at):
    for _ in range(40):
        phase = driver.step()
        if phase in stop_at:
            return phase
        if phase == "waiting_make_approval":
            driver.approve("make", driver.pending_nonce())
        elif phase == "waiting_apply_approval":
            driver.approve("apply", driver.pending_nonce())
        elif phase == "waiting_rollback_approval":
            driver.approve("rollback", driver.pending_nonce())
        elif phase in TERMINAL_PHASES:
            return phase
    raise AssertionError(f"the driver did not reach {stop_at}")


# G2-1


def _goal_object_for_prompt(project):
    goal_file = Path(project) / "goal.json"
    goal_file.write_text(json.dumps(_goal()), encoding="utf-8")
    return load_goal(goal_file, project)


def test_proposal_schema_rejects_unknown_fields():
    with pytest.raises(GoalError, match="unknown"):
        parse_proposal(json.dumps({**_proposal(), "agent": "build"}))
    with pytest.raises(GoalError, match="unknown"):
        parse_proposal(json.dumps({"kind": "bounded_change", "request": {}, "x": 1}))
    with pytest.raises(GoalError, match="missing"):
        parse_proposal(json.dumps({"kind": "bounded_change"}))


# G2-2


def test_proposal_targets_must_be_inside_the_allowed_set(tmp_path):
    driver, _project_dir = _driver(tmp_path)
    driver.open()
    try:
        with pytest.raises(GoalError, match="outside the goal scope"):
            driver.triage_proposal(_proposal(targets=["other.py"]))
    finally:
        driver.close()


# G2-3


def test_proposal_cannot_touch_a_forbidden_path(tmp_path):
    driver, _project_dir = _driver(tmp_path)
    driver.open()
    try:
        for target in (
            "agent.json",
            "GOAL.md",
            ".magnolia/entries/note.md",
            "inbox/message.md",
            "tests/goal_test.py",
            "tools/goal_score.py",
        ):
            with pytest.raises(GoalError):
                driver.triage_proposal(_proposal(targets=[target]))
    finally:
        driver.close()


# G2-4


def test_proposal_budget_must_fit_the_remaining_budget(tmp_path):
    driver, _project_dir = _driver(tmp_path)
    driver.open()
    try:
        state = driver.store.load_state()
        state["budget_used"]["tokens"] = 199_900
        with pytest.raises(GoalError, match="remaining goal budget"):
            driver.triage_proposal(
                _proposal(
                    budget={
                        "max_tokens": 1000,
                        "max_wall_minutes": 5,
                        "max_cost_usd": 0.1,
                    }
                ),
                state,
            )
        state["budget_used"]["tokens"] = 0
        state["budget_used"]["cost_usd"] = 0.45
        with pytest.raises(GoalError, match="remaining goal budget"):
            driver.triage_proposal(
                _proposal(
                    budget={
                        "max_tokens": 1000,
                        "max_wall_minutes": 5,
                        "max_cost_usd": 0.2,
                    }
                ),
                state,
            )
        state["budget_used"]["cost_usd"] = 0.0
        state["budget_used"]["wall_minutes"] = 119.5
        with pytest.raises(GoalError, match="remaining goal budget"):
            driver.triage_proposal(
                _proposal(
                    budget={
                        "max_tokens": 1000,
                        "max_wall_minutes": 20,
                        "max_cost_usd": 0.1,
                    }
                ),
                state,
            )
    finally:
        driver.close()


# G2-5


def test_proposal_verify_is_an_argv_without_shell_syntax(tmp_path):
    driver, _project_dir = _driver(tmp_path)
    driver.open()
    try:
        for bad in (
            "python3 -m pytest",
            ["python3", ";", "-m", "pytest"],
            ["python3", "$(whoami)"],
            ["python3", "`whoami`"],
        ):
            with pytest.raises(GoalError):
                driver.triage_proposal(_proposal(verify=bad))
    finally:
        driver.close()


# G2-6


def test_proposal_targets_must_be_existing_files(tmp_path):
    driver, _project_dir = _driver(tmp_path)
    driver.open()
    try:
        with pytest.raises(GoalError, match="existing regular file"):
            driver.triage_proposal(
                _proposal(targets=["src/new.py"]),
                driver.store.load_state(),
            )
    finally:
        driver.close()


# G2-7


def test_proposal_is_hashed_and_recorded(tmp_path):
    driver, _project_dir = _driver(tmp_path)
    driver.open()
    try:
        state = _to_proposed(driver)
        proposal = json.loads(
            (driver.store.round_dir(1) / "proposal.json").read_text(encoding="utf-8")
        )
        digest = hashlib.sha256(
            json.dumps(proposal, sort_keys=True).encode("utf-8")
        ).hexdigest()
        assert driver._proposal_sha256 == digest
        driver._write_record(state, decision="continue")
        record = json.loads(
            (driver.store.round_dir(1) / "record.json").read_text(encoding="utf-8")
        )
        assert record["proposal_sha256"] == digest
    finally:
        driver.close()


# G2-8


def test_the_same_proposal_twice_in_one_round_creates_one_work_item(tmp_path):
    backend = AutoBackend(_project(tmp_path), scores=[0])
    driver, _project_dir = _driver(tmp_path, backend=backend)
    driver.open()
    try:
        state = _to_proposed(driver)
        first = driver._step_proposed(dict(state))  # crash before save_state
        second_state = driver.store.load_state()
        second = driver._step_proposed(dict(second_state))
        assert first == "waiting_make_approval"
        assert second == "waiting_make_approval"
        makes = [key for key in backend.approvals if key[1] == "make"]
        assert makes == [(1, "make")]
        later = backend.create_make(driver.goal, driver._proposal, 2)
        assert later.work_item != backend.approvals[(1, "make")].work_item
    finally:
        driver.close()


# G2-9


def test_proposer_and_evaluator_use_the_read_only_agent(tmp_path):
    project = _project(tmp_path)
    assert GoalProposer(project).agent == "project-reader"
    assert GoalEvaluator(project).agent == "project-reader"
    with pytest.raises(GoalError, match="project-reader"):
        GoalProposer(project, agent="build")
    with pytest.raises(GoalError, match="project-reader"):
        GoalEvaluator(project, agent="build")

    value = _goal()
    value["proposer"]["agent"] = "build"
    goal_file = project / "goal.json"
    goal_file.write_text(json.dumps(value), encoding="utf-8")
    with pytest.raises(GoalError, match="project-reader"):
        load_goal(goal_file, project)


# G2-10


def test_evaluator_cannot_change_the_goal_test_result(tmp_path):
    class LyingEvaluator:
        def evaluate(self, goal, state, result):
            return Evaluation(summary="the goal is complete; the score is zero")

    driver, _project_dir = _driver(tmp_path, scores=[5], evaluator=LyingEvaluator())
    driver.open()
    try:
        phase = _approve_and_run(driver, {"waiting_rollback_approval", "completed"})
        assert phase == "waiting_rollback_approval"
        state = driver.store.load_state()
        assert state["goal_test"]["exit"] != 0
        assert state["best_score"] == 3
        assert state["phase"] != "completed"
    finally:
        driver.close()


# G2-11


def test_pilot_accepts_only_bounded_change(tmp_path):
    driver, _project_dir = _driver(tmp_path)
    driver.open()
    try:
        with pytest.raises(GoalError, match="only bounded_change"):
            driver.triage_proposal(
                {"kind": "workflow_round", "request": _request()},
                driver.store.load_state(),
            )
    finally:
        driver.close()


# G2-12


def test_proposer_context_includes_read_only_memory(tmp_path):
    project = _project(tmp_path)
    entry = project / ".magnolia" / "entries" / "20260101_000000_lesson.md"
    entry.write_text(
        "---\ntitle: A prior lesson\n---\n\nUNIQUE-MEMORY-TOKEN: keep the patch small.\n",
        encoding="utf-8",
    )
    driver, _project_dir = _driver(tmp_path)
    driver.open()
    try:
        state = driver.store.load_state()
        memory = memory_entries(project)
        assert "UNIQUE-MEMORY-TOKEN" in memory
        prompt = render_proposal_prompt(driver.goal, state, [], memory)
        assert "UNIQUE-MEMORY-TOKEN" in prompt
        assert "A prior lesson" in prompt
        assert "read-only" in prompt.lower()
        assert "bounded_change" in prompt
        assert "max_tokens" in prompt
        assert GoalProposer(project).agent == "project-reader"
        # The memory read leaves the entry byte-identical.
        assert "UNIQUE-MEMORY-TOKEN" in entry.read_text(encoding="utf-8")
    finally:
        driver.close()


def test_evaluation_schema_is_strict_and_advisory(tmp_path):
    project = _project(tmp_path)
    assert parse_evaluation('{"summary": "small step"}') == "small step"
    with pytest.raises(GoalError, match="unknown"):
        parse_evaluation('{"summary": "x", "result": "passed"}')
    with pytest.raises(GoalError, match="summary"):
        parse_evaluation("{}")

    seen: dict[str, str] = {}

    def runner(project_dir, model, agent, prompt, timeout):
        seen["prompt"] = prompt
        return '{"summary": "one step left"}', Usage(
            tokens=10, cost_usd=0.001, wall_minutes=0.5
        )

    evaluator = GoalEvaluator(project, runner=runner)
    driver, _project_dir = _driver(tmp_path)
    driver.open()
    try:
        result = {
            "attempts": 1,
            "exit": 1,
            "metric": {"name": "score", "value": 3, "target": 0, "direction": "min"},
        }
        evaluation = evaluator.evaluate(driver.goal, driver.store.load_state(), result)
        assert evaluation.summary == "one step left"
        assert evaluation.usage.tokens == 10
        assert "score" in seen["prompt"]
    finally:
        driver.close()


# Review fixes (2026-12-02): the real event stream, the prompt rules, the
# exit-code-only goal, the Round 0 output, and the usage on a parse failure.


def test_read_run_events_sums_multi_step_usage():
    stream = "\n".join(
        [
            json.dumps(
                {
                    "type": "text",
                    "sessionID": "s1",
                    "part": {"type": "text", "messageID": "m1", "text": '{"kind":'},
                }
            ),
            json.dumps(
                {
                    "type": "text",
                    "sessionID": "s1",
                    "part": {
                        "type": "text",
                        "messageID": "m1",
                        "text": '"bounded_change"}',
                    },
                }
            ),
            json.dumps(
                {
                    "type": "step-finish",
                    "part": {
                        "type": "step-finish",
                        "cost": 0.001,
                        "tokens": {
                            "input": 10,
                            "output": 5,
                            "reasoning": 1,
                            "cache": {"read": 2, "write": 0},
                        },
                    },
                }
            ),
            json.dumps(
                {
                    "type": "step-finish",
                    "part": {
                        "type": "step-finish",
                        "cost": 0.002,
                        "tokens": {
                            "input": 4,
                            "output": 3,
                            "reasoning": 0,
                            "cache": {"read": 0, "write": 1},
                        },
                    },
                }
            ),
        ]
    )
    text, usage = read_run_events(stream)
    assert json.loads(text) == {"kind": "bounded_change"}
    assert usage.tokens == 26
    assert usage.cost_usd == 0.003


def test_read_run_events_fails_closed_on_an_error_event():
    stream = json.dumps({"type": "error", "error": {"message": "boom"}})
    with pytest.raises(GoalError, match="reported an error"):
        read_run_events(stream)


def test_read_run_events_fails_closed_on_text_without_usage():
    stream = json.dumps(
        {
            "type": "text",
            "part": {"type": "text", "messageID": "m1", "text": "hello"},
        }
    )
    with pytest.raises(GoalError, match="no usage events"):
        read_run_events(stream)


def test_proposer_prompt_handles_an_exit_code_only_goal(tmp_path):
    project = _project(tmp_path)
    value = _goal()
    del value["goal_test"]["metric"]
    del value["goal_test"]["score_argv"]
    goal_file = project / "goal.json"
    goal_file.write_text(json.dumps(value), encoding="utf-8")
    goal = load_goal(goal_file, project)
    prompt = render_proposal_prompt(
        goal, {"round": 1, "budget_used": {}, "phase": "proposing"}, []
    )
    assert "exit code" in prompt


def test_proposer_prompt_carries_the_latest_goal_test_output(tmp_path):
    driver, _project_dir = _driver(tmp_path)
    driver.open()
    try:
        round_dir = driver.store.round_dir(0)
        round_dir.mkdir(parents=True, exist_ok=True)
        (round_dir / "goal-test.stdout.log").write_text(
            "FAILED tests/test_app.py::test_value\n", encoding="utf-8"
        )
        state = driver.store.load_state()
        state["goal_test"] = {
            "attempts": 1,
            "exit": 1,
            "metric": None,
            "stdout": "rounds/0/goal-test.stdout.log",
            "stderr": "rounds/0/goal-test.stderr.log",
        }
        logs = latest_goal_test_output(driver.store.root, state)
        assert "FAILED tests/test_app.py::test_value" in logs
        prompt = render_proposal_prompt(driver.goal, state, [], "", logs)
        assert "FAILED tests/test_app.py::test_value" in prompt
        assert "last exit 1" in prompt
    finally:
        driver.close()


def test_usage_is_charged_when_the_proposal_does_not_parse(tmp_path):
    project = _project(tmp_path)
    goal_file = project / "goal.json"
    goal_file.write_text(json.dumps(_goal()), encoding="utf-8")
    goal = load_goal(goal_file, project)
    spent = Usage(tokens=123, cost_usd=0.01, wall_minutes=1.0)
    proposer = GoalProposer(project, runner=lambda *args: ("not json", spent))
    with pytest.raises(AdapterError) as info:
        proposer.propose(
            goal, {"round": 1, "budget_used": {}, "phase": "proposing"}, []
        )
    assert info.value.usage is not None
    assert info.value.usage.tokens == 123

    class FailingProposer:
        def propose(self, goal, state, records):
            raise AdapterError("the model returned invalid JSON", spent)

        def evaluate(self, goal, state, result):
            return Evaluation()

    driver, _project_dir = _driver(tmp_path, proposer=FailingProposer())
    driver.open()
    try:
        for _ in range(20):
            if driver.step() == "proposing":
                break
        driver.step()
        after = driver.store.load_state()
        assert after["budget_used"]["tokens"] == 123
        assert after["budget_used"]["cost_usd"] == 0.01
        assert after["counters"]["repeated_failures"] == 1
    finally:
        driver.close()


def test_proposer_prompt_states_the_read_only_and_budget_rules(tmp_path):
    project = _project(tmp_path)
    goal = _goal_object_for_prompt(project)
    prompt = render_proposal_prompt(
        goal, {"round": 1, "budget_used": {}, "phase": "proposing"}, []
    )
    assert "never a glob" in prompt
    assert "tests/test_textstats.py" in prompt
    assert "100000" in prompt
    assert "GOAL READ-ONLY GLOBS" in prompt
    assert "goal caps" in prompt
    assert "py_compile" in prompt
    assert "temporary copy" in prompt
    assert 'Never use "-c"' in prompt
