"""G4: the goal human door in the front."""

from __future__ import annotations

import fcntl
import json
import sys
from pathlib import Path

import pytest

from router_runner import front, front_goal
from router_runner.goal_driver import (
    Approval,
    GoalDriver,
    JobStatus,
    Proposal,
    Usage,
)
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


def _project(tmp_path):
    return make_scratch_project(
        tmp_path,
        "pilot",
        {
            "src/app.py": "VALUE = 3\n",
            "tests/goal_test.py": GOAL_TEST,
            "tools/goal_score.py": SCORE,
        },
    )


def _goal():
    return {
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


def _goal_file(project):
    path = Path(project) / "goal.json"
    path.write_text(json.dumps(_goal()), encoding="utf-8")
    return path


def _proposal():
    return {
        "kind": "bounded_change",
        "request": {
            "title": "fix app",
            "request": "set VALUE to 0",
            "targets": ["src/app.py"],
            "read_only": ["tests/goal_test.py", "tools/goal_score.py"],
            "verify": [sys.executable, "-m", "pytest", "-q"],
            "budget": {
                "max_tokens": 50_000,
                "max_wall_minutes": 20,
                "max_cost_usd": 0.2,
            },
        },
    }


class FakeProposer:
    def propose(self, goal, state, records):
        return Proposal(_proposal())

    def evaluate(self, goal, state, result):
        return None


class FakeBackend:
    def __init__(self):
        self.items: dict[str, str] = {}
        self.approved: list[tuple[str, str | None]] = []
        self.started: list[str] = []
        self.stopped: list[str] = []
        self.counter = 0

    def _new(self, step):
        self.counter += 1
        work_item = f"wi_{step}_{self.counter}"
        self.items[work_item] = "candidate"
        return Approval(
            work_item=work_item,
            nonce=f"nonce{self.counter}",
            content_hash=f"hash{self.counter}",
            step=step,
        )

    def create_make(self, goal, proposal, round_no):
        return self._new("make")

    def create_apply(self, goal, make, patch_sha256, round_no):
        return self._new("apply")

    def create_rollback(self, goal, apply, round_no):
        return self._new("rollback")

    def approve_work_item(self, work_item, nonce=None):
        self.approved.append((work_item, nonce))
        self.items[work_item] = "queued"

    def start(self, work_item):
        self.started.append(work_item)
        self.items[work_item] = "running"

    def status(self, work_item):
        return JobStatus(self.items.get(work_item, "queued"), "running")

    def stop(self, work_item):
        self.stopped.append(work_item)
        self.items[work_item] = "stopped"

    def usage(self, work_item):
        return Usage()


def _started(tmp_path, *, backend=None, proposer=None):
    project = _project(tmp_path)
    goal_file = _goal_file(project)
    backend = backend or FakeBackend()
    proposer = proposer or FakeProposer()
    answer = front_goal.goal_start(
        "pilot",
        goal_file,
        goal_id="pilot",
        root=tmp_path,
        proposer=proposer,
        backend=backend,
    )
    return project, goal_file, backend, proposer, answer


def _non_terminal_phase(project):
    return "proposing"


# G4-1


def test_goal_start_creates_the_store_and_runs_round_0(tmp_path):
    project, _goal_file_path, _backend, _proposer, answer = _started(tmp_path)
    assert answer["goal_id"] == "pilot"
    assert answer["phase"] == "waiting_make_approval"
    assert (Path(project) / ".magnolia" / "goals" / "pilot" / "state.json").is_file()
    assert (
        Path(project)
        / ".magnolia"
        / "goals"
        / "pilot"
        / "rounds"
        / "0"
        / "goal-test.json"
    ).is_file()


# G4-2


def test_goal_status_reports_phase_round_budget_last_decision_goal_test(tmp_path):
    _started(tmp_path)
    status = front_goal.goal_status("pilot", "pilot", root=tmp_path)
    assert status["phase"] == "waiting_make_approval"
    assert status["round"] == 1
    assert status["budget_used"]["jobs"] == 1
    assert status["goal_test"]["exit"] == 1
    assert "best_score" in status
    assert status["files_at_best"] is True
    assert status["pending"]["content_hash"]


# G4-3 and G4-8


def test_goal_approve_needs_a_terminal(tmp_path, monkeypatch):
    _started(tmp_path)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    with pytest.raises(front.FrontError) as error:
        front_goal.goal_approve(
            "pilot", "pilot", 1, "make", "nonce-none", root=tmp_path
        )
    assert error.value.code == 3
    decision = (
        Path(tmp_path)
        / "opencode_cc_mem"
        / "projects"
        / "pilot"
        / ".magnolia"
        / "goals"
        / "pilot"
        / "rounds"
        / "1"
        / "make-decision.json"
    )
    assert not decision.is_file()

    code = front.main(
        [
            "goal",
            "approve",
            "--lane",
            "pilot",
            "--goal-id",
            "pilot",
            "--round",
            "1",
            "--step",
            "make",
            "--nonce",
            "n",
        ]
    )
    assert code == 3


# G4-4


def test_goal_approve_wraps_the_work_item_approval(tmp_path):
    project, _goal_file_path, backend, proposer, _answer = _started(tmp_path)
    state = front_goal.goal_status("pilot", "pilot", root=tmp_path)
    pending = state["pending"]
    answer = front_goal.goal_approve(
        "pilot",
        "pilot",
        1,
        "make",
        pending["nonce"],
        root=tmp_path,
        require_terminal=False,
        backend=backend,
        spawn=False,
    )
    assert answer["work_item"] == pending["work_item"]
    assert backend.approved[0] == (pending["work_item"], pending["nonce"])
    decision = (
        Path(project)
        / ".magnolia"
        / "goals"
        / "pilot"
        / "rounds"
        / "1"
        / "make-decision.json"
    )
    assert json.loads(decision.read_text(encoding="utf-8"))["verdict"] == "approved"

    GoalDriver(project, "pilot", proposer=proposer, backend=backend).run(once=True)
    with pytest.raises(front_goal.GoalFrontError) as error:
        front_goal.goal_approve(
            "pilot",
            "pilot",
            1,
            "make",
            pending["nonce"],
            root=tmp_path,
            require_terminal=False,
            backend=backend,
            spawn=False,
        )
    assert error.value.code == 3


# G4-5


def test_goal_reject_records_a_round_failure_without_stopping(tmp_path):
    project, _goal_file_path, backend, _proposer, _answer = _started(tmp_path)
    front_goal.goal_reject(
        "pilot",
        "pilot",
        1,
        reason="not this change",
        root=tmp_path,
        backend=backend,
        spawn=False,
    )
    store = Path(project) / ".magnolia" / "goals" / "pilot"
    assert not (store / "STOP").exists()
    decision = json.loads(
        (store / "rounds" / "1" / "make-decision.json").read_text(encoding="utf-8")
    )
    assert decision["verdict"] == "rejected"
    assert decision["reason"] == "not this change"


# G4-6


def test_goal_stop_stops_the_goal_without_the_driver_lock(tmp_path):
    project, _goal_file_path, backend, _proposer, _answer = _started(tmp_path)
    status = front_goal.goal_status("pilot", "pilot", root=tmp_path)
    front_goal.goal_approve(
        "pilot",
        "pilot",
        1,
        "make",
        status["pending"]["nonce"],
        root=tmp_path,
        require_terminal=False,
        backend=backend,
        spawn=False,
    )
    store = Path(project) / ".magnolia" / "goals" / "pilot"
    driver = GoalDriver(project, "pilot", proposer=_proposer, backend=backend)
    driver.open()  # hold both locks while `goal stop` runs
    try:
        for _ in range(6):
            if driver.step() == "running_make":
                break
        answer = front_goal.goal_stop("pilot", "pilot", root=tmp_path, backend=backend)
        assert (store / "STOP").is_file()
        assert answer["work_items"]
        assert answer["work_items"][0] in backend.stopped
    finally:
        driver.close()


def test_goal_stop_stops_a_queued_work_item(tmp_path):
    _project_dir, _goal_file_path, backend, _proposer, _answer = _started(tmp_path)
    status = front_goal.goal_status("pilot", "pilot", root=tmp_path)
    front_goal.goal_approve(
        "pilot",
        "pilot",
        1,
        "make",
        status["pending"]["nonce"],
        root=tmp_path,
        require_terminal=False,
        backend=backend,
        spawn=False,
    )
    answer = front_goal.goal_stop("pilot", "pilot", root=tmp_path, backend=backend)
    assert answer["work_items"] == [status["pending"]["work_item"]]
    assert backend.stopped == [status["pending"]["work_item"]]


# G4-7


def test_goal_log_lists_the_rounds_and_the_kill_ledger(tmp_path):
    project, _goal_file_path, _backend, _proposer, _answer = _started(tmp_path)
    store = Path(project) / ".magnolia" / "goals" / "pilot"
    (store / "rounds" / "1" / "record.json").write_text(
        json.dumps(
            {
                "schema": 1,
                "round": 1,
                "proposal_sha256": "abc",
                "make": None,
                "apply": None,
                "rollback": None,
                "goal_test": None,
                "budget_used": {
                    "tokens": 0,
                    "cost_usd": 0.0,
                    "wall_minutes": 0.0,
                    "jobs": 0,
                },
                "counters": {
                    "no_progress_rounds": 0,
                    "repeated_failures": 0,
                    "goal_test_failures": 0,
                },
                "decision": "continue",
                "kill": None,
            }
        ),
        encoding="utf-8",
    )
    (store / "kill-ledger.jsonl").write_text(
        json.dumps(
            {"rule": "no_progress", "round": 2, "condition": "3", "evidence": "x"}
        )
        + "\n",
        encoding="utf-8",
    )
    answer = front_goal.goal_log("pilot", "pilot", root=tmp_path)
    assert len(answer["rounds"]) == 1
    assert answer["rounds"][0]["decision"] == "continue"
    assert answer["kill_ledger"][0]["rule"] == "no_progress"


# G4-9


def test_approve_on_a_crashed_driver_resumes_the_loop(tmp_path, monkeypatch):
    _project_dir, _goal_file_path, backend, _proposer, _answer = _started(tmp_path)
    calls = []
    monkeypatch.setattr(
        front_goal, "spawn_once", lambda project, goal_id, **kw: calls.append(goal_id)
    )
    status = front_goal.goal_status("pilot", "pilot", root=tmp_path)
    front_goal.goal_approve(
        "pilot",
        "pilot",
        1,
        "make",
        status["pending"]["nonce"],
        root=tmp_path,
        require_terminal=False,
        backend=backend,
        spawn=True,
    )
    assert calls == ["pilot"]


# G4-10


def test_goal_start_refuses_an_existing_live_store(tmp_path):
    project, goal_file, backend, proposer, _answer = _started(tmp_path)
    with pytest.raises(front_goal.GoalFrontError) as error:
        front_goal.goal_start(
            "pilot",
            goal_file,
            goal_id="pilot",
            root=tmp_path,
            proposer=proposer,
            backend=backend,
        )
    assert error.value.code == 2
    with pytest.raises(front_goal.GoalFrontError) as error:
        front_goal.goal_start(
            "pilot",
            goal_file,
            goal_id="pilot",
            force=True,
            root=tmp_path,
            proposer=proposer,
            backend=backend,
        )
    assert error.value.code == 3

    store = Path(project) / ".magnolia" / "goals" / "pilot"
    state = json.loads((store / "state.json").read_text(encoding="utf-8"))
    state["phase"] = "completed"
    state["pending_approval"] = None
    (store / "state.json").write_text(json.dumps(state), encoding="utf-8")
    answer = front_goal.goal_start(
        "pilot",
        goal_file,
        goal_id="pilot",
        force=True,
        root=tmp_path,
        proposer=proposer,
        backend=backend,
    )
    backups = list((Path(project) / ".magnolia" / "goals").glob("pilot.bak-*"))
    assert backups
    assert answer["goal_id"] == "pilot"


# G4-11


def test_goal_status_shows_the_pending_nonce(tmp_path):
    _started(tmp_path)
    status = front_goal.goal_status("pilot", "pilot", root=tmp_path)
    assert status["pending"]["nonce"]
    assert status["pending"]["step"] == "make"


# G4-12


def test_approve_after_stop_is_refused(tmp_path):
    project, _goal_file_path, backend, _proposer, _answer = _started(tmp_path)
    store = Path(project) / ".magnolia" / "goals" / "pilot"
    (store / "STOP").write_text("stop\n", encoding="utf-8")
    status = front_goal.goal_status("pilot", "pilot", root=tmp_path)
    with pytest.raises(front_goal.GoalFrontError, match="STOP exists") as error:
        front_goal.goal_approve(
            "pilot",
            "pilot",
            1,
            "make",
            status["pending"]["nonce"],
            root=tmp_path,
            require_terminal=False,
            backend=backend,
            spawn=False,
        )
    assert error.value.code == 3


def test_goal_resume_spawns_and_refuses_under_stop(tmp_path, monkeypatch):
    project, _goal_file_path, _backend, _proposer, _answer = _started(tmp_path)
    calls = []
    monkeypatch.setattr(
        front_goal,
        "spawn_once",
        lambda project_dir, goal_id, **kw: calls.append((goal_id, kw.get("root"))),
    )
    answer = front_goal.goal_resume("pilot", "pilot", root=tmp_path)
    assert answer["started"] is True
    assert calls and calls[0][0] == "pilot"
    store = Path(project) / ".magnolia" / "goals" / "pilot"
    (store / "STOP").write_text("stop\n", encoding="utf-8")
    with pytest.raises(front_goal.GoalFrontError, match="stopped") as error:
        front_goal.goal_resume("pilot", "pilot", root=tmp_path)
    assert error.value.code == 3


def test_goal_reject_with_a_step_and_under_stop(tmp_path, monkeypatch):
    project, _goal_file_path, backend, _proposer, _answer = _started(tmp_path)
    front_goal.goal_reject(
        "pilot",
        "pilot",
        1,
        step="make",
        reason="no",
        root=tmp_path,
        backend=backend,
        spawn=False,
    )
    store = Path(project) / ".magnolia" / "goals" / "pilot"
    decision = json.loads(
        (store / "rounds" / "1" / "make-decision.json").read_text(encoding="utf-8")
    )
    assert decision["verdict"] == "rejected"
    (store / "STOP").write_text("stop\n", encoding="utf-8")
    calls = []
    monkeypatch.setattr(front_goal, "spawn_once", lambda *a, **k: calls.append(a))
    front_goal.goal_reject(
        "pilot",
        "pilot",
        1,
        step="make",
        reason="again",
        root=tmp_path,
        backend=backend,
        spawn=True,
    )
    assert calls == []


def test_goal_start_refuses_when_another_goal_is_active(tmp_path):
    project, goal_file, backend, proposer, _answer = _started(tmp_path)
    active = Path(project) / ".magnolia" / "goals" / "active.lock"
    handle = active.open("a+")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(front_goal.GoalFrontError) as error:
            front_goal.goal_start(
                "pilot",
                goal_file,
                goal_id="second",
                root=tmp_path,
                proposer=proposer,
                backend=backend,
            )
        assert error.value.code == 3
    finally:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


def test_the_evaluator_is_wired_into_the_driver(tmp_path):
    from router_runner.goal_propose import GoalEvaluator

    project, _goal_file_path, backend, proposer, _answer = _started(tmp_path)
    built = front_goal._evaluator_for(project)
    assert isinstance(built, GoalEvaluator)
    sentinel = object()
    driver = front_goal._driver(
        project,
        "pilot",
        proposer=proposer,
        backend=backend,
        evaluator=sentinel,
    )
    assert driver.evaluator is sentinel


def test_spawn_once_passes_the_evaluator_and_the_root(tmp_path, monkeypatch):
    project = _project(tmp_path)
    captured = {}

    class Dummy:
        pid = 4242

    def fake_popen(argv, **kwargs):
        captured["argv"] = argv
        captured["env"] = kwargs.get("env")
        return Dummy()

    monkeypatch.setattr(front_goal.subprocess, "Popen", fake_popen)
    pid = front_goal.spawn_once(project, "pilot", root=tmp_path)
    assert pid == 4242
    assert "--evaluator" in captured["argv"]
    assert "router_runner.goal_propose:build_evaluator" in captured["argv"]
    assert captured["env"]["MAGNOLIA_GOAL_ROOT"] == str(tmp_path)
    assert captured["env"]["MAGNOLIA_GOAL_ID"] == "pilot"
