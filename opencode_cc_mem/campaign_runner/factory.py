"""Build a campaign runner: one code path for the command line and for task packs.

``campaign_runner.cli`` and the bounded-change task pack both call
:func:`build_runner`. A campaign runs the same way, whoever starts it: the
protocol copy is verified, the run directory must sit inside the project, and
the worker gets the project directory of the campaign in its environment.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from .jobs import CompchemJobBackend, FakeJobBackend, JobController
from .models import CampaignError, Protocol, protocol_sha256
from .reviewers import Reviewer
from .runner import CampaignRunner, RunnerConfig, WorkerFactory
from .service import ensure_service, merge_agent_steps
from .state import CampaignStore
from .workers import OpenCodeExecutor

ROOT = Path(__file__).resolve().parents[1]
WORKER_AGENT = "campaign-worker"
REVIEWER_AGENT = "campaign-reviewer"


def default_binary() -> str:
    return os.environ.get(
        "MAGNOLIA_OPENCODE_V2_BIN",
        str(Path.home() / ".local/share/magnolia-v2/bin/opencode"),
    )


def default_db() -> str:
    return os.environ.get(
        "OPENCODE_DB",
        str(Path.home() / ".local/share/opencode/opencode-v2.db"),
    )


def derive_project_dir(run_dir: Path) -> Path:
    if run_dir.parent.name != "runs":
        raise CampaignError(
            f"cannot derive project directory from {run_dir}; pass --project-dir"
        )
    return run_dir.parent.parent


def protocol_models(protocol: Protocol) -> list[str]:
    """Return every model the campaign may call through the service."""
    models = [protocol.worker.model]
    if protocol.worker.hard_stage_model:
        models.append(protocol.worker.hard_stage_model)
    models.extend(stage.model for stage in protocol.stages if stage.model)
    if protocol.reviewer.enabled:
        if protocol.reviewer.model:
            models.append(protocol.reviewer.model)
        if protocol.reviewer.alternate_model:
            models.append(protocol.reviewer.alternate_model)
    return models


def service_settings(protocol: Protocol) -> tuple[str, list[str]]:
    """OPENCODE_CONFIG_CONTENT and required agents for the dedicated service.

    Observed on OpenCode 2.3.0: the step limit in OPENCODE_CONFIG_CONTENT
    reaches a dedicated service only from the service's own environment at
    start, so the limits of both agents are given to the service.
    """

    steps = {WORKER_AGENT: protocol.worker.max_steps}
    if protocol.reviewer.enabled:
        steps[REVIEWER_AGENT] = protocol.reviewer.max_steps
    config = merge_agent_steps(os.environ.get("OPENCODE_CONFIG_CONTENT"), steps)
    return config, list(steps)


@dataclass(frozen=True)
class BuiltRunner:
    """A runner and the environment its worker runs with.

    The environment holds the service password when a service was started.
    Treat it as secret: never print it, never write it into a receipt.
    """

    runner: CampaignRunner
    environment: Mapping[str, str]


def build_runner(
    store: CampaignStore,
    project_dir: str | Path | None = None,
    protocol: Protocol | None = None,
    *,
    job_backend: Any = "compchem",
    distill_on_complete: bool = False,
    distill_db: str | None = None,
    opencode_bin: str | None = None,
    server: str | None = None,
    db: str | None = None,
    start_service: bool = True,
    worker_factory: WorkerFactory | None = None,
) -> BuiltRunner:
    """Build the runner of one initialized campaign.

    ``protocol`` may be given. The control copy is verified either way: a copy
    that is not canonical stops the runner here (``CampaignError``).

    ``worker_factory`` replaces the OpenCode worker. Tests use it for a worker
    that costs no tokens; every other part is real.
    """

    verified = store.verify_protocol()
    if protocol is not None and protocol_sha256(protocol) != protocol_sha256(verified):
        raise CampaignError("protocol differs from the control copy of the campaign")
    protocol = verified
    resolved_project = (
        Path(project_dir).resolve() if project_dir else derive_project_dir(store.run_dir)
    )
    if not resolved_project.is_dir():
        raise CampaignError(f"project directory does not exist: {resolved_project}")
    try:
        store.run_dir.relative_to((resolved_project / "runs").resolve())
    except ValueError as exc:
        raise CampaignError(
            f"run directory must be inside {resolved_project / 'runs'}"
        ) from exc
    if protocol.project != resolved_project.name:
        raise CampaignError(
            f"protocol project '{protocol.project}' does not match "
            f"project directory '{resolved_project.name}'"
        )
    if job_backend == "fake" and os.environ.get("MAGNOLIA_TESTING") != "1":
        raise CampaignError("fake job backend requires MAGNOLIA_TESTING=1")
    binary = opencode_bin or default_binary()
    server_url = server or os.environ.get("MAGNOLIA_OPENCODE_SERVER")
    database = db or default_db()

    # The worker runs for this project only (plan P6). Its values win over
    # the environment of the process that starts the campaign.
    environment: dict[str, str] = {
        "MAGNOLIA_PROJECT_DIR": str(resolved_project),
        "MAGNOLIA_ROOT": str(resolved_project.parents[1]),
    }
    uses_models = any(stage.type == "opencode" for stage in protocol.stages)
    needs_service = worker_factory is None and uses_models and not server_url and start_service
    if needs_service:
        config_content, required_agents = service_settings(protocol)
        try:
            record = ensure_service(
                resolved_project,
                binary,
                database,
                config_content=config_content,
                required_agents=required_agents,
                models=protocol_models(protocol),
            )
        except Exception as exc:
            raise CampaignError(f"dedicated opencode service unavailable: {exc}") from exc
        server_url = f"http://127.0.0.1:{record['port']}"
        environment["OPENCODE_SERVER_PASSWORD"] = str(record["password"])
        environment["OPENCODE_SERVER_USERNAME"] = "opencode"

    def default_worker_factory(model: str, timeout: int) -> OpenCodeExecutor:
        return OpenCodeExecutor(
            binary=binary,
            model=model,
            agent=WORKER_AGENT,
            server_url=server_url,
            db_path=database,
            environment=environment,
            timeout_seconds=timeout,
            max_steps=protocol.worker.max_steps,
        )

    reviewer = None
    if protocol.reviewer.enabled:
        reviewer = Reviewer(
            binary=binary,
            server_url=server_url,
            db_path=database,
            environment=environment,
            timeout_seconds=protocol.reviewer.timeout_seconds,
            max_retries=protocol.reviewer.repair_attempts,
            max_steps=protocol.reviewer.max_steps,
        )
    backend: Any
    if isinstance(job_backend, str):
        backend = FakeJobBackend() if job_backend == "fake" else CompchemJobBackend()
    else:
        # A test passes a real backend object (for example a FakeJobBackend with
        # a scripted status queue). The runner uses it as it is.
        backend = job_backend
    jobs = JobController(
        store,
        resolved_project,
        backend,
        max_parallel_jobs=protocol.budget.max_parallel_jobs,
    )
    runner = CampaignRunner(
        store,
        resolved_project,
        RunnerConfig(
            worker_factory=worker_factory or default_worker_factory,
            jobs=jobs,
            reviewer=reviewer,
            # A test double has no session in the OpenCode database. Its usage
            # comes from the double itself, so no database is read.
            usage_db=None if worker_factory is not None else database,
            distill_on_complete=distill_on_complete,
            distill_db=database if distill_db is None else distill_db,
        ),
    )
    return BuiltRunner(runner=runner, environment=environment)
