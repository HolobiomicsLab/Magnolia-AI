"""Permission boundary in a rendered project config (Phase 3)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from fnmatch import fnmatchcase
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]  # opencode_cc_mem
MAGNOLIA = ROOT / "softwares" / "bin" / "magnolia"

SHARED = (
    "opencode_cc_mem/rules/magnolia.md",
    "opencode_cc_mem/AGENTS.md",
    "opencode_cc_mem/.opencode/plugins/x.ts",
    "opencode_cc_mem/docs/x.md",
)


def _effect(rules: list[dict], action: str, resource: str) -> str:
    """OpenCode v2 order: last matching rule wins; base default allows."""
    matching = [
        rule for rule in rules
        if rule["action"] in (action, "*") and fnmatchcase(resource, rule["resource"])
    ]
    return matching[-1]["effect"] if matching else "allow"


def _render(tmp_path: Path, overrides_builder=None) -> tuple[Path, dict]:
    tree = tmp_path / "tree"
    oc = tree / "opencode_cc_mem"
    (oc / "softwares" / "bin").mkdir(parents=True)
    (oc / "projects" / "gui" / ".magnolia").mkdir(parents=True)
    (oc / ".magnolia").mkdir(parents=True)
    shutil.copy2(MAGNOLIA, oc / "softwares" / "bin" / "magnolia")
    shutil.copy(ROOT / "opencode.json.template", oc / "opencode.json.template")
    if overrides_builder is not None:
        overrides_builder(tree / "opencode_cc_mem" / "projects" / "gui" / ".magnolia")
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
    return tree.resolve(), cfg


def test_magnolia_render_enforces_permission_boundary(tmp_path):
    root, cfg = _render(tmp_path)
    perms = cfg["permissions"]
    assert "permission" not in cfg  # no legacy v1 block survives
    assert "~/repos" not in json.dumps(perms)
    assert "@@MAGNOLIA_ROOT@@" not in json.dumps(perms)
    assert len([p for p in perms if p["action"] == "shell"]) == 1
    r = str(root)

    # 1) Own non-symlinked project file is editable (not denied).
    own_file = f"{r}/opencode_cc_mem/projects/gui/foo.py"
    assert _effect(perms, "edit", own_file) == "allow"
    # Own entry alias path (symlinked data-root store) is allowed externally.
    assert _effect(perms, "external_directory", own_file) == "allow"

    # 2) Sibling projects are denied (tree entry path and canonical data path).
    assert _effect(perms, "external_directory",
                   f"{r}/opencode_cc_mem/projects/bots/secret.md") == "deny"
    assert _effect(perms, "external_directory",
                   "/data/projects/bots/secret.md") == "deny"
    assert {"action": "external_directory", "resource": "*", "effect": "deny"} in perms

    # 3) Tree internals stay denied.
    for path in (f"{r}/opencode_cc_mem/.magnolia/llm-setup.json",
                 f"{r}/opencode_cc_mem/logs/compchem-tools-http.log"):
        assert _effect(perms, "external_directory", path) == "deny", path

    # 4) Shared paths: external + read allowed, edit denied.
    for rel in SHARED:
        path = f"{r}/{rel}"
        assert _effect(perms, "external_directory", path) == "allow", path
        assert _effect(perms, "read", path) == "allow", path
        assert _effect(perms, "edit", path) == "deny", path

    # 5) OpenCode shell stays denied.
    assert _effect(perms, "shell", "git status") == "deny"


def test_project_permission_overrides_append_last_and_validate(tmp_path):
    holder = {}

    def build_overrides(mag: Path) -> None:
        root = str((tmp_path / "tree").resolve())
        holder["rules"] = f"{root}/opencode_cc_mem/rules/magnolia.md"
        (mag / "model-overrides.json").write_text(json.dumps({
            "permissions": [
                {"action": "edit", "resource": holder["rules"], "effect": "allow"},
                "not-a-dict",
                {"action": "edit", "resource": "missing-effect"},
            ]
        }), encoding="utf-8")

    root, cfg = _render(tmp_path, overrides_builder=build_overrides)
    perms = cfg["permissions"]
    assert perms[-1] == {"action": "edit", "resource": holder["rules"], "effect": "allow"}
    # Override is last, so it wins over the template's edit deny for that path.
    assert _effect(perms, "edit", holder["rules"]) == "allow"
    # Invalid entries are dropped; other shared paths remain denied for edit.
    assert _effect(perms, "edit", f"{root}/opencode_cc_mem/AGENTS.md") == "deny"
    assert all(isinstance(p, dict) for p in perms)
