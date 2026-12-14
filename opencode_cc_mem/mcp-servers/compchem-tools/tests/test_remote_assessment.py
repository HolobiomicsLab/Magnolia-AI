"""Remote post-run assessment: bundle, command, parse, failure."""

from __future__ import annotations

import json
import subprocess
import sys

from compchem_tools.analysis import remote


def _run_dir(tmp_path):
    run_dir = tmp_path / "run"
    out = run_dir / "output"
    (out / "01_caprieval").mkdir(parents=True)
    (out / "01_caprieval" / "io.json").write_text("{}")
    (out / "01_caprieval" / "capri_ss.tsv").write_text("a\tb\n")
    (out / "02_clustfcc").mkdir()
    (out / "02_clustfcc" / "clustfcc.txt").write_text("cluster 1\n")
    (out / "13_contactmap").mkdir()
    (out / "13_contactmap" / "cluster1_interchain_contacts.tsv").write_text(
        "res1\tres2\tca-ca-cont-probability\tca-ca-dist\tcontact-type\t"
        "shortest-cont-probability\tshortest-dist\n"
        "A-80-ASP\tB-13-PHE\t0.85\t8.5\tnegative-apolar\t0.75\t4.7\n"
    )
    return run_dir


def test_bundle_runs_standalone(tmp_path):
    run_dir = _run_dir(tmp_path)
    proc = subprocess.run(
        [sys.executable, "-c", remote.build_bundle(), str(run_dir), "haddock3", "0"],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout.strip().splitlines()[-1])
    assert data["overall"] == "pass"
    assert data["metrics"]["cluster_count"] == 1


def test_remote_command_uses_srun(monkeypatch):
    monkeypatch.setattr(
        remote.ssh_slurm,
        "_cfg",
        lambda c: {"default_account": "acct", "default_qos": "qos1",
                   "default_partition": "cpucourt"},
    )
    cmd = remote.remote_command("site", "batch")
    assert cmd.startswith("srun ")
    assert "--account=acct" in cmd
    assert "--qos=qos1" in cmd
    assert "--partition=cpucourt" in cmd
    assert cmd.endswith("python3 -")
    assert remote.remote_command("site", "login") == "python3 -"


def test_remote_command_omits_empty_qos(monkeypatch):
    monkeypatch.setattr(
        remote.ssh_slurm,
        "_cfg",
        lambda c: {"default_account": "acct", "default_qos": ""},
    )
    assert "--qos=" not in remote.remote_command("site", "batch")


def test_remote_ssh_puts_double_dash_before_host(monkeypatch):
    monkeypatch.setattr(
        remote.ssh_slurm,
        "_cfg",
        lambda c: {"ssh_host": "host", "assessment_mode": "batch"},
    )
    calls = []

    class Proc:
        returncode = 0
        stdout = '{"overall": "pass", "metrics": {}, "quality_flags": []}\n'
        stderr = ""

    def fake_run(argv, **kwargs):
        calls.append(argv)
        return Proc()

    monkeypatch.setattr(remote.subprocess, "run", fake_run)
    remote.run_remote_assessment(
        cluster="site", remote_run_dir="/r", tool="haddock3", exit_code=0
    )
    argv = calls[0]
    assert "--" in argv
    assert argv.index("--") < argv.index("host")


def test_run_remote_assessment_unknown_cluster(monkeypatch):
    def raise_cfg(cluster):
        raise RuntimeError("unknown cluster")

    monkeypatch.setattr(remote.ssh_slurm, "_cfg", raise_cfg)
    result = remote.run_remote_assessment(
        cluster="missing", remote_run_dir="/r", tool="haddock3", exit_code=0
    )
    assert result["ok"] is False
    assert "cluster config error" in result["message"]


def test_run_remote_assessment_scans_past_trailing_noise(monkeypatch):
    monkeypatch.setattr(
        remote.ssh_slurm,
        "_cfg",
        lambda c: {"ssh_host": "host", "assessment_mode": "batch"},
    )

    class Proc:
        returncode = 0
        stdout = '{"overall": "pass", "metrics": {}, "quality_flags": []}\nsrun: warning\n'
        stderr = ""

    monkeypatch.setattr(remote.subprocess, "run", lambda *a, **k: Proc())
    result = remote.run_remote_assessment(
        cluster="site", remote_run_dir="/r", tool="haddock3", exit_code=0
    )
    assert result["ok"] is True
    assert result["assessment"]["overall"] == "pass"


def test_bundle_compiles():
    bundle = remote.build_bundle()
    assert "analyze_haddock3 = analyze" in bundle
    compile(bundle, "<test>", "exec")


def test_assessment_mode_for(monkeypatch):
    monkeypatch.setattr(remote.ssh_slurm, "_cfg", lambda c: {"assessment_mode": "login"})
    assert remote.assessment_mode_for("site") == "login"
    monkeypatch.setattr(remote.ssh_slurm, "_cfg", lambda c: {})
    assert remote.assessment_mode_for("site") == "batch"


def test_run_remote_assessment_parses_json(monkeypatch):
    monkeypatch.setattr(
        remote.ssh_slurm,
        "_cfg",
        lambda c: {"ssh_host": "host", "assessment_mode": "batch"},
    )

    class Proc:
        returncode = 0
        stdout = 'noise line\n{"overall": "pass", "metrics": {}, "quality_flags": []}\n'
        stderr = ""

    monkeypatch.setattr(remote.subprocess, "run", lambda *a, **k: Proc())
    result = remote.run_remote_assessment(
        cluster="site", remote_run_dir="/r", tool="haddock3", exit_code=0
    )
    assert result["ok"] is True
    assert result["assessment"]["overall"] == "pass"


def test_run_remote_assessment_failure(monkeypatch):
    monkeypatch.setattr(
        remote.ssh_slurm,
        "_cfg",
        lambda c: {"ssh_host": "host", "assessment_mode": "batch"},
    )

    class Proc:
        returncode = 1
        stdout = ""
        stderr = "srun: error: invalid account\n"

    monkeypatch.setattr(remote.subprocess, "run", lambda *a, **k: Proc())
    result = remote.run_remote_assessment(
        cluster="site", remote_run_dir="/r", tool="haddock3", exit_code=0
    )
    assert result["ok"] is False
    assert "invalid account" in result["message"]
