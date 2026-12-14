"""Run the post-run analyzer on the cluster, not on the login node.

The analyzer is small and standard-library only (assessor.py plus the HADDOCK3
analyzer). This module builds one standalone script from those two files and
runs it as a tiny job:

- ``assessment_mode: batch`` (default): ``srun`` with one core, 1 GB and five
  minutes, the script on stdin;
- ``assessment_mode: login``: the login node, only for a site whose own
  documentation allows short scripts there;
- ``assessment_mode: ask``: do not run; the poller fetches the results and
  assesses them locally.

The run directory stays on the cluster. Only the JSON assessment comes back.
"""

from __future__ import annotations

import json
import shlex
import subprocess
from functools import lru_cache
from pathlib import Path
from typing import Any

from compchem_tools.tools import clusters, ssh_slurm

ANALYSIS_DIR = Path(__file__).resolve().parent
DEFAULT_TIMEOUT = 300


def _strip_imports(source: str) -> str:
    kept: list[str] = []
    for line in source.splitlines():
        stripped = line.lstrip()
        if stripped.startswith("from __future__"):
            continue
        if stripped.startswith("from ") or stripped.startswith("import "):
            continue
        kept.append(line)
    return "\n".join(kept)


@lru_cache(maxsize=1)
def build_bundle() -> str:
    """One standalone script: haddock3.py, then assessor.py, then a main."""
    haddock3 = _strip_imports((ANALYSIS_DIR / "haddock3.py").read_text(encoding="utf-8"))
    assessor = _strip_imports((ANALYSIS_DIR / "assessor.py").read_text(encoding="utf-8"))
    header = (
        "from __future__ import annotations\n"
        "import json, sys\n"
        "from collections import defaultdict\n"
        "from pathlib import Path\n"
        "from typing import Any, Callable\n"
    )
    main = (
        "\nif __name__ == '__main__':\n"
        "    if len(sys.argv) < 4:\n"
        "        raise SystemExit('usage: analyzer RUN_DIR TOOL EXIT_CODE')\n"
        "    print(json.dumps(assess_run(sys.argv[1], sys.argv[2], int(sys.argv[3]))))\n"
    )
    bundle = (
        header
        + "\n"
        + haddock3
        + "\n\nanalyze_haddock3 = analyze\n\n"
        + assessor
        + main
    )
    # Fail here, locally, if textual import stripping corrupted the bundle.
    # On the cluster the same error would be one opaque stderr line.
    compile(bundle, "<magnolia-analyzer-bundle>", "exec")
    return bundle


def remote_command(cluster: str, mode: str) -> str:
    """The remote shell command that runs ``python3 -`` with the bundle."""
    cfg = ssh_slurm._cfg(cluster)
    if mode == "login":
        return "python3 -"
    parts = ["srun"]
    account = str(cfg.get("default_account") or "").strip()
    qos = str(cfg.get("default_qos") or "").strip()
    partition = str(cfg.get("default_partition") or "").strip()
    if account:
        parts.append(f"--account={shlex.quote(account)}")
    if qos:
        parts.append(f"--qos={shlex.quote(qos)}")
    if partition:
        parts.append(f"--partition={shlex.quote(partition)}")
    parts += ["--time=00:05:00", "--ntasks=1", "--cpus-per-task=1", "--mem=1G", "python3", "-"]
    return " ".join(parts)


def assessment_mode_for(cluster: str) -> str:
    """The site's policy: batch, login or ask. Unknown sites are batch."""
    return clusters.assessment_mode(ssh_slurm._cfg(cluster))


def run_remote_assessment(
    *,
    cluster: str,
    remote_run_dir: str,
    tool: str,
    exit_code: int,
    timeout: int = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Assess one finished run on the cluster. Returns ok + assessment/message."""
    try:
        cfg = ssh_slurm._cfg(cluster)
    except Exception as exc:  # config error: unknown cluster, bad YAML
        return {"ok": False, "message": f"cluster config error: {exc}"}
    mode = clusters.assessment_mode(cfg)
    if mode == "ask":
        return {"ok": False, "message": "assessment_mode is ask; not run"}
    host = cfg.get("ssh_host")
    if not host:
        return {"ok": False, "message": f"cluster {cluster!r} has no ssh_host"}
    command = remote_command(cluster, mode)
    argv = [
        "ssh",
        "-o", "BatchMode=yes",
        "-o", "ConnectTimeout=15",
        "--",
        host,
        f"{command} {shlex.quote(remote_run_dir)} {shlex.quote(tool)} {int(exit_code)}",
    ]
    try:
        proc = subprocess.run(
            argv,
            input=build_bundle(),
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "message": f"remote assessment timed out after {timeout}s"}
    except OSError as exc:
        return {"ok": False, "message": str(exc)}
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip().splitlines()[-1:] or ["no output"]
        return {"ok": False, "message": f"remote assessment exited {proc.returncode}: {detail[0]}"}
    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    if not lines:
        return {"ok": False, "message": "remote assessment returned no output"}
    # Take the last line that looks like a valid assessment: srun may print a
    # warning after the JSON.
    data: Any = None
    for line in reversed(lines):
        try:
            candidate = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(candidate, dict) and candidate.get("overall") in ("pass", "warning", "fail"):
            data = candidate
            break
    if data is None:
        return {"ok": False, "message": "remote assessment returned no valid JSON"}
    return {"ok": True, "assessment": data}
