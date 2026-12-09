"""Unit tests for compchem_tools.tools.ssh_slurm.

All tests use the `fake_subprocess` fixture (see conftest.py) to avoid
touching the real network. Integration tests against the live Azzurra
cluster live in test_ssh_slurm_integration.py and are gated by the
MAGNOLIA_INTEGRATION_AZZURRA env var.
"""
from __future__ import annotations
from pathlib import Path
from subprocess import CompletedProcess
import json
import pytest
import yaml
from compchem_tools.tools import clusters, ssh_slurm


def test_cluster_config_has_azzurra():
    # Read the PACKAGED profile, not the merged view: a developer machine's
    # ~/.config/magnolia/clusters.yaml legitimately overrides the account.
    cfg = yaml.safe_load(clusters.PACKAGED_CLUSTERS.read_text())["clusters"]["azzurra"]
    assert cfg["ssh_host"] == "azzurra"
    # The packaged profile carries no group account (public repo); the real
    # account lives in ~/.config/magnolia/clusters.yaml on each user's machine.
    assert cfg["default_account"] == ""
    # default_qos is intentionally empty (commit ad2aa09): Slurm auto-assigns QOS
    # from the association; passing an explicit --qos can trip QOSGrpCpuLimit
    # on this site (see rules/hpc_cluster.template.md).
    assert cfg["default_qos"] == ""
    assert cfg["default_partition"] == "cpucourt"
    assert cfg["tunnel_script"] == "hpc_tunnel.sh"


def test_ssh_builds_argv_with_batchmode_and_alias(fake_subprocess):
    fake_subprocess.canned["echo hello"] = CompletedProcess(
        args=[], returncode=0, stdout="hello\n", stderr=""
    )
    result = ssh_slurm._ssh("azzurra", "echo hello")
    assert result.returncode == 0
    assert result.stdout == "hello\n"
    assert len(fake_subprocess.calls) == 1
    call = fake_subprocess.calls[0]
    assert call[0] == "ssh"
    assert "-o" in call and "BatchMode=yes" in call
    assert "azzurra" in call
    assert call[-1] == "echo hello"


def test_rsync_push_builds_argv_with_mkpath(fake_subprocess, tmp_path):
    local = tmp_path / "myrun"
    local.mkdir()
    ssh_slurm._rsync_push(local, "azzurra", "/workspace/testuser/test")
    call = fake_subprocess.calls[0]
    assert call[0] == "rsync"
    assert "-az" in call
    assert "--mkpath" in call
    assert call[-2] == f"{local}/"
    assert call[-1] == "azzurra:/workspace/testuser/test/"


def test_rsync_pull_builds_argv_with_stats(fake_subprocess, tmp_path):
    local = tmp_path / "myrun"
    ssh_slurm._rsync_pull("azzurra", "/workspace/testuser/test", local)
    call = fake_subprocess.calls[0]
    assert call[0] == "rsync"
    assert "--stats" in call
    assert call[-2] == "azzurra:/workspace/testuser/test/"
    assert call[-1] == f"{local}/"


def test_ensure_tunnel_success(fake_subprocess):
    fake_subprocess.canned["hpc_tunnel.sh"] = CompletedProcess(
        args=[], returncode=0, stdout="", stderr="[hpc_tunnel] tunnel already up\n"
    )
    # Should not raise
    ssh_slurm._ensure_tunnel()
    call = fake_subprocess.calls[0]
    assert call[0] == "hpc_tunnel.sh"


def test_ensure_tunnel_failure_raises(fake_subprocess):
    fake_subprocess.canned["hpc_tunnel.sh"] = CompletedProcess(
        args=[], returncode=4, stdout="", stderr="[hpc_tunnel] ERROR: timeout\n"
    )
    with pytest.raises(RuntimeError, match="tunnel.*exit.*4"):
        ssh_slurm._ensure_tunnel()


def test_ensure_master_success(fake_subprocess):
    fake_subprocess.canned["-O check"] = CompletedProcess(
        args=[], returncode=0, stdout="", stderr="Master running (pid=31938)\n"
    )
    ssh_slurm._ensure_master("azzurra")  # should not raise
    call = fake_subprocess.calls[0]
    assert call[0] == "ssh"
    assert "-O" in call and "check" in call
    assert "BatchMode=yes" in call
    assert "azzurra" in call


def test_ensure_master_failure_raises_with_fix_command(fake_subprocess):
    # Tunnel up but no live SSH master (2FA enforced on Azzurra).
    fake_subprocess.canned["-O check"] = CompletedProcess(
        args=[], returncode=255, stdout="",
        stderr="Control socket connect(/...): No such file or directory\n",
    )
    with pytest.raises(RuntimeError) as ei:
        ssh_slurm._ensure_master("azzurra")
    msg = str(ei.value)
    # The error must tell the user exactly what to run (light user action):
    assert "ssh azzurra hostname" in msg
    assert "2FA" in msg


def test_write_sbatch_script_generates_expected_directives(tmp_path):
    local_run_dir = tmp_path / "myrun"
    local_run_dir.mkdir()
    ssh_slurm._write_sbatch_script(
        local_run_dir,
        job_name="test_job",
        account="testaccount",
        qos="qos_test",
        partition="cpucourt",
        gres="",
        time_limit="00:30:00",
        ncores=4,
        memory="4GB",
        modulefiles_use="$HOME/modulefiles",
        tool="xtb",
        command="xtb input.xyz --opt",
    )
    script = (local_run_dir / "job.slurm").read_text()
    for line in [
        "#SBATCH --job-name=test_job",
        "#SBATCH --account=testaccount",
        "#SBATCH --qos=qos_test",
        "#SBATCH --partition=cpucourt",
        "#SBATCH --time=00:30:00",
        "#SBATCH --cpus-per-task=4",
        "#SBATCH --mem=4GB",
        "set -euo pipefail",
        "module purge",
        "module use $HOME/modulefiles",
        "module load xtb/local",
        'cd "$SLURM_SUBMIT_DIR"',
        "xtb input.xyz --opt",
    ]:
        assert line in script, f"missing {line!r}"


def test_write_sbatch_script_without_tool_omits_module_load(tmp_path):
    local_run_dir = tmp_path / "myrun"
    local_run_dir.mkdir()
    ssh_slurm._write_sbatch_script(
        local_run_dir,
        job_name="raw_cmd",
        account="testaccount",
        qos="qos_test",
        partition="cpucourt",
        gres="",
        time_limit="00:30:00",
        ncores=1,
        memory="1GB",
        modulefiles_use="$HOME/modulefiles",
        tool=None,
        command="echo hello",
    )
    script = (local_run_dir / "job.slurm").read_text()
    assert "module load" not in script
    assert "echo hello" in script


def test_parse_sbatch_jobid_extracts_number():
    assert ssh_slurm._parse_sbatch_jobid("Submitted batch job 11331448\n") == "11331448"


def test_parse_sbatch_jobid_handles_trailing_whitespace():
    assert ssh_slurm._parse_sbatch_jobid("Submitted batch job 999  \n\n") == "999"


def test_parse_sbatch_jobid_returns_none_on_malformed_output():
    assert ssh_slurm._parse_sbatch_jobid("error: invalid partition\n") is None
    assert ssh_slurm._parse_sbatch_jobid("") is None


def test_submit_writes_sbatch_rsyncs_calls_sbatch_writes_yaml(
    fake_subprocess, tmp_path, monkeypatch
):
    project_dir = tmp_path / "myproject"
    (project_dir / ".magnolia" / "runs").mkdir(parents=True)
    local_run_dir = project_dir / "runs" / "haddock3_TEST"
    local_run_dir.mkdir(parents=True)
    (local_run_dir / "input.cfg").write_text("# dummy input\n")

    fake_subprocess.canned["hpc_tunnel.sh"] = CompletedProcess([], 0, "", "")
    fake_subprocess.canned["sbatch"] = CompletedProcess(
        [], 0, "Submitted batch job 11331448\n", ""
    )

    monkeypatch.setattr(
        "compchem_tools.tools.ssh_slurm._generate_run_id",
        lambda tool: f"{tool}_20260529_140000",
    )

    result = ssh_slurm.submit(
        command="haddock3 input.cfg",
        working_dir=str(local_run_dir),
        project_dir=str(project_dir),
        cluster="azzurra",
        account="testaccount",
        qos="qos_test",
        partition="cpucourt",
        job_name="test_haddock",
        ncores=4,
        memory="4GB",
        time_limit="00:30:00",
        tool="haddock3",
    )

    assert result["success"] is True
    assert result["job_id"] == "11331448"
    assert result["run_id"] == "haddock3_20260529_140000"

    cmds = [" ".join(c) for c in fake_subprocess.calls]
    assert any("hpc_tunnel.sh" in c for c in cmds)
    assert any("rsync -az --mkpath" in c for c in cmds)
    # sbatch is invoked from inside the remote run dir so SLURM_SUBMIT_DIR
    # resolves correctly. The argv reaching subprocess.run is
    # ["ssh", "-o", "BatchMode=yes", "azzurra", "cd /path && sbatch job.slurm"].
    assert any("ssh -o BatchMode=yes azzurra cd " in c and "&& sbatch job.slurm" in c for c in cmds)

    assert (local_run_dir / "job.slurm").exists()
    assert "haddock3 input.cfg" in (local_run_dir / "job.slurm").read_text()

    yaml_files = list((project_dir / ".magnolia" / "runs").glob("*_haddock3_20260529_140000.yaml"))
    assert len(yaml_files) == 1
    import yaml as yamlpkg
    record = yamlpkg.safe_load(yaml_files[0].read_text())
    assert record["lifecycle"] == "submitted"
    assert record["remote"]["cluster"] == "azzurra"
    assert record["remote"]["job_id"] == "11331448"
    assert record["remote"]["account"] == "testaccount"


def _make_project(tmp_path):
    project_dir = tmp_path / "myproject"
    (project_dir / ".magnolia" / "runs").mkdir(parents=True)
    local_run_dir = project_dir / "runs" / "x"
    local_run_dir.mkdir(parents=True)
    return project_dir, local_run_dir


def test_submit_tunnel_failure_returns_tunnel_failed(fake_subprocess, tmp_path):
    project_dir, local_run_dir = _make_project(tmp_path)
    fake_subprocess.canned["hpc_tunnel.sh"] = CompletedProcess([], 4, "", "[hpc_tunnel] timeout\n")
    result = ssh_slurm.submit(
        command="echo hi",
        working_dir=str(local_run_dir),
        project_dir=str(project_dir),
        cluster="azzurra",
        tool=None,
    )
    assert result["success"] is False
    assert result["error_kind"] == "tunnel_failed"


def test_submit_master_down_returns_master_down(fake_subprocess, tmp_path):
    project_dir, local_run_dir = _make_project(tmp_path)
    fake_subprocess.canned["hpc_tunnel.sh"] = CompletedProcess([], 0, "", "")
    # Tunnel up but no live SSH master (2FA enforced) -> -O check fails fast
    # before any rsync/sbatch is attempted.
    fake_subprocess.canned["-O check"] = CompletedProcess(
        [], 255, "", "Control socket connect: No such file or directory\n"
    )
    result = ssh_slurm.submit(
        command="echo hi",
        working_dir=str(local_run_dir),
        project_dir=str(project_dir),
        cluster="azzurra",
        tool=None,
    )
    assert result["success"] is False
    assert result["error_kind"] == "master_down"
    assert "ssh azzurra hostname" in result["error"]
    # No rsync/sbatch should have been attempted once the master is down.
    cmds = [" ".join(c) for c in fake_subprocess.calls]
    assert not any("rsync" in c for c in cmds)
    assert not any("sbatch" in c for c in cmds)


def test_submit_unknown_cluster_returns_unknown_cluster(fake_subprocess, tmp_path):
    project_dir, local_run_dir = _make_project(tmp_path)
    result = ssh_slurm.submit(
        command="echo hi",
        working_dir=str(local_run_dir),
        project_dir=str(project_dir),
        cluster="some-other-cluster",
        tool=None,
    )
    assert result["success"] is False
    assert result["error_kind"] == "unknown_cluster"


def test_submit_sbatch_rejected_returns_sbatch_rejected(fake_subprocess, tmp_path):
    project_dir, local_run_dir = _make_project(tmp_path)
    fake_subprocess.canned["hpc_tunnel.sh"] = CompletedProcess([], 0, "", "")
    # NB: canned key must not collide with pytest's tmp_path basename, which
    # may contain "sbatch" (the test function name). Match the ssh argv instead.
    fake_subprocess.canned["&& sbatch job.slurm"] = CompletedProcess(
        [], 1, "", "sbatch: error: QOSGrpCpuLimit\n"
    )
    result = ssh_slurm.submit(
        command="echo hi",
        working_dir=str(local_run_dir),
        project_dir=str(project_dir),
        cluster="azzurra",
        tool=None,
    )
    assert result["success"] is False
    assert result["error_kind"] == "sbatch_rejected"
    assert "QOSGrpCpuLimit" in result["details"]["stderr"]


def test_submit_rsync_push_failure_returns_rsync_push_failed(fake_subprocess, tmp_path):
    project_dir, local_run_dir = _make_project(tmp_path)
    fake_subprocess.canned["hpc_tunnel.sh"] = CompletedProcess([], 0, "", "")
    fake_subprocess.canned["rsync -az --mkpath"] = CompletedProcess(
        [], 23, "", "rsync error: some files could not be transferred\n"
    )
    result = ssh_slurm.submit(
        command="echo hi",
        working_dir=str(local_run_dir),
        project_dir=str(project_dir),
        cluster="azzurra",
        tool=None,
    )
    assert result["success"] is False
    assert result["error_kind"] == "rsync_push_failed"


def test_submit_records_effective_resources(fake_subprocess, tmp_path):
    """A0: the submit-time run record carries the resolved resource request."""
    project_dir, local_run_dir = _make_project(tmp_path)
    fake_subprocess.canned["hpc_tunnel.sh"] = CompletedProcess([], 0, "", "")
    fake_subprocess.canned["&& sbatch job.slurm"] = CompletedProcess(
        [], 0, "Submitted batch job 4242\n", ""
    )
    result = ssh_slurm.submit(
        command="echo hi",
        working_dir=str(local_run_dir),
        project_dir=str(project_dir),
        cluster="azzurra",
        tool="haddock3",
        ncores=8,
        memory="32GB",
        time_limit="04:00:00",
    )
    assert result["success"] is True, result
    runs = [p for p in (project_dir / ".magnolia" / "runs").glob("*.yaml")
            if p.name != "INDEX.yaml"]
    assert len(runs) == 1
    rec = yaml.safe_load(runs[0].read_text())
    cfg = ssh_slurm.CLUSTER_CONFIG["azzurra"]
    assert rec["resources"] == {
        "ncores": 8,
        "memory": "32GB",
        "time_limit": "04:00:00",
        "scheduler": "ssh-slurm",
        "cluster": "azzurra",
        "partition": cfg["default_partition"],
        "account": cfg["default_account"],
        "qos": cfg["default_qos"],
    }


def test_parse_sacct_completed_row():
    line = "11331448|COMPLETED|0:0|00:00:42|256M|00:00:38|2026-05-29T14:00:10|2026-05-29T14:00:52|gpu06"
    parsed = ssh_slurm._parse_sacct(line)
    assert parsed["state"] == "COMPLETED"
    assert parsed["exit_code"] == "0:0"
    assert parsed["elapsed"] == "00:00:42"
    assert parsed["max_rss"] == "256M"
    assert parsed["ave_cpu"] == "00:00:38"
    assert parsed["start"] == "2026-05-29T14:00:10"
    assert parsed["end"] == "2026-05-29T14:00:52"
    assert parsed["node_list"] == "gpu06"


def test_parse_sacct_empty_returns_none():
    assert ssh_slurm._parse_sacct("") is None
    assert ssh_slurm._parse_sacct("\n") is None


def test_parse_sacct_malformed_returns_none():
    assert ssh_slurm._parse_sacct("not|enough|fields") is None


@pytest.mark.parametrize("state,expected", [
    ("PD", "running"),
    ("CF", "running"),
    ("R", "running"),
    ("S", "running"),
    ("CG", "running"),
    ("CD", "completed"),
    ("COMPLETED", "completed"),
    ("F", "failed"),
    ("FAILED", "failed"),
    ("TO", "failed"),
    ("TIMEOUT", "failed"),
    ("NF", "failed"),
    ("BF", "failed"),
    ("OOM", "failed"),
    ("DL", "failed"),
    ("PR", "failed"),
    ("RV", "failed"),
    ("CA", "cancelled"),
    ("CANCELLED", "cancelled"),
    ("CANCELLED+", "cancelled"),
    ("WHATEVER", "failed"),  # unknown state → conservative
])
def test_state_to_lifecycle(state, expected):
    assert ssh_slurm._state_to_lifecycle(state) == expected


def test_state_to_lifecycle_terminal_flag():
    assert ssh_slurm._is_terminal("COMPLETED") is True
    assert ssh_slurm._is_terminal("FAILED") is True
    assert ssh_slurm._is_terminal("CANCELLED") is True
    assert ssh_slurm._is_terminal("RUNNING") is False
    assert ssh_slurm._is_terminal("PENDING") is False


def test_check_returns_completed_state_with_resources(fake_subprocess, tmp_path):
    project_dir = tmp_path / "p"
    (project_dir / ".magnolia" / "runs").mkdir(parents=True)

    ssh_slurm._PROJECT_MANAGER.record_run(
        project_dir=str(project_dir),
        run_id="haddock3_20260529_140000",
        tool="haddock3",
        status=None,
        lifecycle="submitted",
        remote={"cluster": "azzurra", "job_id": "11331448"},
    )

    fake_subprocess.canned["hpc_tunnel.sh"] = CompletedProcess([], 0, "", "")
    fake_subprocess.canned["sacct -j 11331448"] = CompletedProcess(
        [], 0,
        "11331448|COMPLETED|0:0|00:00:42|256M|00:00:38|2026-05-29T14:00:10|2026-05-29T14:00:52|gpu06\n",
        "",
    )

    result = ssh_slurm.check(
        job_id="11331448",
        cluster="azzurra",
        project_dir=str(project_dir),
    )

    assert result["success"] is True
    assert result["state"] == "COMPLETED"
    assert result["lifecycle"] == "completed"
    assert result["terminal"] is True
    assert result["elapsed"] == "00:00:42"
    assert result["max_rss"] == "256M"

    yaml_files = list((project_dir / ".magnolia" / "runs").glob("*_haddock3_20260529_140000.yaml"))
    import yaml as yamlpkg
    rec = yamlpkg.safe_load(yaml_files[0].read_text())
    assert rec["lifecycle"] == "completed"
    assert rec["remote"]["slurm"]["state"] == "COMPLETED"
    assert rec["remote"]["slurm"]["elapsed"] == "00:00:42"


def test_check_falls_back_to_squeue_when_sacct_empty(fake_subprocess, tmp_path):
    project_dir = tmp_path / "p"
    (project_dir / ".magnolia" / "runs").mkdir(parents=True)

    fake_subprocess.canned["hpc_tunnel.sh"] = CompletedProcess([], 0, "", "")
    fake_subprocess.canned["sacct"] = CompletedProcess([], 0, "", "")
    fake_subprocess.canned["squeue"] = CompletedProcess([], 0, "PD\n", "")

    result = ssh_slurm.check(
        job_id="99999",
        cluster="azzurra",
        project_dir=str(project_dir),
    )

    assert result["success"] is True
    assert result["state"] == "PD"
    assert result["lifecycle"] == "running"
    assert result["terminal"] is False


def test_cancel_calls_scancel_and_updates_lifecycle(fake_subprocess, tmp_path):
    project_dir = tmp_path / "p"
    (project_dir / ".magnolia" / "runs").mkdir(parents=True)
    ssh_slurm._PROJECT_MANAGER.record_run(
        project_dir=str(project_dir),
        run_id="haddock3_20260529_140000",
        tool="haddock3",
        status=None,
        lifecycle="running",
        remote={"cluster": "azzurra", "job_id": "11331448"},
    )

    fake_subprocess.canned["hpc_tunnel.sh"] = CompletedProcess([], 0, "", "")
    fake_subprocess.canned["scancel 11331448"] = CompletedProcess([], 0, "", "")

    result = ssh_slurm.cancel(
        job_id="11331448",
        cluster="azzurra",
        project_dir=str(project_dir),
    )

    assert result["success"] is True
    assert result["lifecycle"] == "cancelled"

    cmds = [" ".join(c) for c in fake_subprocess.calls]
    assert any("scancel 11331448" in c for c in cmds)

    import yaml as yamlpkg
    yaml_files = list((project_dir / ".magnolia" / "runs").glob("*_haddock3_20260529_140000.yaml"))
    rec = yamlpkg.safe_load(yaml_files[0].read_text())
    assert rec["lifecycle"] == "cancelled"


def test_fetch_pulls_run_dir_and_updates_fetched_at(fake_subprocess, tmp_path):
    project_dir = tmp_path / "p"
    (project_dir / ".magnolia" / "runs").mkdir(parents=True)
    local_run_dir = project_dir / "runs" / "haddock3_TEST"
    local_run_dir.mkdir(parents=True)
    ssh_slurm._PROJECT_MANAGER.record_run(
        project_dir=str(project_dir),
        run_id="haddock3_20260529_140000",
        tool="haddock3",
        status=None,
        lifecycle="completed",
        remote={
            "cluster": "azzurra",
            "job_id": "11331448",
            "local_run_dir": str(local_run_dir),
            "remote_run_dir": "/workspace/testuser/magnolia/p/runs/haddock3_20260529_140000",
        },
    )

    fake_subprocess.canned["hpc_tunnel.sh"] = CompletedProcess([], 0, "", "")
    fake_subprocess.canned["rsync"] = CompletedProcess(
        [], 0,
        "Number of files: 12 (reg: 10, dir: 2)\nNumber of regular files transferred: 10\n",
        "",
    )

    result = ssh_slurm.fetch(
        job_id="11331448",
        project_dir=str(project_dir),
    )

    assert result["success"] is True
    assert result["files_fetched"] == 10

    import yaml as yamlpkg
    yaml_files = list((project_dir / ".magnolia" / "runs").glob("*_haddock3_20260529_140000.yaml"))
    rec = yamlpkg.safe_load(yaml_files[0].read_text())
    assert rec["lifecycle"] == "fetched"
    assert "fetched_at" in rec["remote"]


def test_fetch_missing_yaml_returns_run_record_missing(fake_subprocess, tmp_path):
    project_dir = tmp_path / "p"
    (project_dir / ".magnolia" / "runs").mkdir(parents=True)
    result = ssh_slurm.fetch(
        job_id="99999",
        project_dir=str(project_dir),
    )
    assert result["success"] is False
    assert result["error_kind"] == "run_record_missing"


def test_fetch_missing_local_run_dir_in_yaml_returns_run_record_missing(fake_subprocess, tmp_path):
    """Regression: Path("") is truthy (it's Path('.')), so the old validation
    silently rsync'd into CWD when local_run_dir was missing.
    """
    project_dir = tmp_path / "p"
    (project_dir / ".magnolia" / "runs").mkdir(parents=True)
    # Record a run whose remote block lacks local_run_dir
    ssh_slurm._PROJECT_MANAGER.record_run(
        project_dir=str(project_dir),
        run_id="haddock3_BROKEN",
        tool="haddock3",
        status=None,
        lifecycle="completed",
        remote={
            "cluster": "azzurra",
            "job_id": "77777",
            "remote_run_dir": "/workspace/testuser/some/path",
            # local_run_dir intentionally absent
        },
    )
    fake_subprocess.canned["hpc_tunnel.sh"] = CompletedProcess([], 0, "", "")
    result = ssh_slurm.fetch(
        job_id="77777",
        project_dir=str(project_dir),
    )
    assert result["success"] is False
    assert result["error_kind"] == "run_record_missing"
    # Critical: rsync MUST NOT have been called
    cmds = [" ".join(c) for c in fake_subprocess.calls]
    assert not any("rsync" in c for c in cmds), f"rsync should not have been called: {cmds}"


# ── M7: jobs.py scheduler dispatch + fetch_job_results MCP tool ───────────────


def test_submit_job_dispatches_ssh_slurm_to_module(fake_subprocess, tmp_path, monkeypatch):
    from compchem_tools.tools.jobs import submit_job as submit_job_underlying

    project_dir = tmp_path / "p"
    (project_dir / ".magnolia" / "runs").mkdir(parents=True)
    local_run_dir = project_dir / "runs" / "x"
    local_run_dir.mkdir(parents=True)

    fake_subprocess.canned["hpc_tunnel.sh"] = CompletedProcess([], 0, "", "")
    fake_subprocess.canned["&& sbatch job.slurm"] = CompletedProcess(
        [], 0, "Submitted batch job 22222\n", ""
    )
    monkeypatch.setattr(
        "compchem_tools.tools.ssh_slurm._generate_run_id",
        lambda tool: f"{tool}_FIXED",
    )

    result = submit_job_underlying(
        command="echo hi",
        working_dir=str(local_run_dir),
        scheduler="ssh-slurm",
        cluster="azzurra",
        project_dir=str(project_dir),
        tool="xtb",
    )
    assert result["success"] is True
    assert result["job_id"] == "22222"
    assert result["scheduler"] == "ssh-slurm"


def test_check_job_dispatches_ssh_slurm_to_module(fake_subprocess, tmp_path):
    from compchem_tools.tools.jobs import check_job as check_job_underlying
    project_dir = tmp_path / "p"
    (project_dir / ".magnolia" / "runs").mkdir(parents=True)
    fake_subprocess.canned["hpc_tunnel.sh"] = CompletedProcess([], 0, "", "")
    fake_subprocess.canned["sacct -j 33333"] = CompletedProcess(
        [], 0,
        "33333|RUNNING|0:0|00:00:30||00:00:25|2026-05-29T14:00:00|Unknown|compute01\n",
        "",
    )
    result = check_job_underlying(
        job_id="33333", scheduler="ssh-slurm",
        cluster="azzurra", project_dir=str(project_dir),
    )
    assert result["success"] is True
    assert result["state"] == "RUNNING"
    assert result["lifecycle"] == "running"


def test_cancel_job_dispatches_ssh_slurm_to_module(fake_subprocess, tmp_path):
    from compchem_tools.tools.jobs import cancel_job as cancel_job_underlying
    project_dir = tmp_path / "p"
    (project_dir / ".magnolia" / "runs").mkdir(parents=True)
    ssh_slurm._PROJECT_MANAGER.record_run(
        project_dir=str(project_dir),
        run_id="xtb_TEST",
        tool="xtb",
        status=None,
        lifecycle="running",
        remote={"cluster": "azzurra", "job_id": "44444"},
    )
    fake_subprocess.canned["hpc_tunnel.sh"] = CompletedProcess([], 0, "", "")
    fake_subprocess.canned["scancel 44444"] = CompletedProcess([], 0, "", "")
    result = cancel_job_underlying(
        job_id="44444", scheduler="ssh-slurm",
        cluster="azzurra", project_dir=str(project_dir),
    )
    assert result["success"] is True
    assert result["lifecycle"] == "cancelled"


def test_fetch_job_results_mcp_tool_returns_json(fake_subprocess, tmp_path):
    from compchem_tools.server import fetch_job_results as fetch_mcp_tool
    # FastMCP 3.2's @mcp.tool() returns the underlying (captured-wrapped)
    # function directly, callable as-is — there is no .fn wrapper.
    fetch_mcp = fetch_mcp_tool
    project_dir = tmp_path / "p"
    (project_dir / ".magnolia" / "runs").mkdir(parents=True)
    local_run_dir = project_dir / "runs" / "x"
    local_run_dir.mkdir(parents=True)
    ssh_slurm._PROJECT_MANAGER.record_run(
        project_dir=str(project_dir),
        run_id="xtb_20260529_140000",
        tool="xtb",
        status=None,
        lifecycle="completed",
        remote={
            "cluster": "azzurra",
            "job_id": "55555",
            "local_run_dir": str(local_run_dir),
            "remote_run_dir": "/workspace/testuser/magnolia/p/runs/xtb_20260529_140000",
        },
    )
    fake_subprocess.canned["hpc_tunnel.sh"] = CompletedProcess([], 0, "", "")
    fake_subprocess.canned["rsync"] = CompletedProcess(
        [], 0, "Number of regular files transferred: 3\n", ""
    )
    out = fetch_mcp(job_id="55555", project_dir=str(project_dir))
    # MCP tool returns a JSON string
    data = json.loads(out)
    assert data["success"] is True
    assert data["files_fetched"] == 3
