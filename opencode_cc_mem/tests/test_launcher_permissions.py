"""Permission boundary in a rendered project config (Phase 3)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]  # opencode_cc_mem
MAGNOLIA = ROOT / "softwares" / "bin" / "magnolia"


def test_magnolia_render_keeps_template_permission_boundary(tmp_path):
    tree = tmp_path / "tree"
    oc = tree / "opencode_cc_mem"
    (oc / "softwares" / "bin").mkdir(parents=True)
    (oc / "projects" / "gui" / ".magnolia").mkdir(parents=True)
    (oc / ".magnolia").mkdir(parents=True)
    shutil.copy2(MAGNOLIA, oc / "softwares" / "bin" / "magnolia")
    shutil.copy(ROOT / "opencode.json.template", oc / "opencode.json.template")
    fake = tmp_path / "fake-opencode"
    fake.write_text("#!/bin/sh\necho 'opencode v2.3.0'\n", encoding="utf-8")
    fake.chmod(0o755)

    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("MAGNOLIA_", "COMPCHEM_TOOLS_"))}
    env.update({
        "MAGNOLIA_OPENCODE_V2": "1",
        "MAGNOLIA_ALLOW_NONMASTER": "1",
        "MAGNOLIA_OPENCODE_V2_BIN": str(fake),
    })
    result = subprocess.run(
        [str(oc / "softwares" / "bin" / "magnolia"), "--yes", "--print-env", "gui"],
        capture_output=True, text=True, env=env, timeout=40,
    )
    assert result.returncode == 0, result.stderr
    cfg = json.loads((oc / "projects" / "gui" / "opencode.json").read_text())
    perms = cfg["permissions"]
    root = str(tree.resolve())
    assert {"action": "external_directory", "resource": "*", "effect": "deny"} in perms
    assert {"action": "external_directory",
            "resource": f"{root}/opencode_cc_mem/*", "effect": "allow"} in perms
    assert {"action": "read",
            "resource": f"{root}/opencode_cc_mem/*", "effect": "allow"} in perms
    assert {"action": "edit",
            "resource": f"{root}/opencode_cc_mem/*", "effect": "deny"} in perms
    assert {"action": "shell", "resource": "*", "effect": "deny"} in perms
    assert "~/repos" not in json.dumps(perms)
    assert "@@MAGNOLIA_ROOT@@" not in json.dumps(perms)
    # No legacy v1 permission block or duplicate translation rules survived.
    assert "permission" not in cfg
    assert len([p for p in perms if p["action"] == "shell"]) == 1
