import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import test from "node:test";
import { pathToFileURL, fileURLToPath } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const PLUGIN_ROOT = resolve(__dirname, "..");
const REPO_ROOT = resolve(PLUGIN_ROOT, "../..");
const FRONT_ROOT = existsSync(
  "/home/tjiang/repos/project_magnolia-front/opencode_cc_mem/router_runner/front.py",
)
  ? "/home/tjiang/repos/project_magnolia-front"
  : REPO_ROOT;
const PYTHON_BIN = existsSync("/home/tjiang/repos/project_magnolia/.venv/bin/python3")
  ? "/home/tjiang/repos/project_magnolia/.venv/bin/python3"
  : "python3";

const artifacts = await import(
  pathToFileURL(resolve(PLUGIN_ROOT, "dist", "artifacts.js")).href
);

test("D3 artifact Python probes stay strictly ASCII and guard relative paths", () => {
  assert.equal(/^[\x00-\x7f]*$/.test(artifacts.ARTIFACT_LIST_PY), true);
  assert.equal(/^[\x00-\x7f]*$/.test(artifacts.ARTIFACT_READ_PY), true);

  assert.equal(artifacts.assertSafeRelPath("runs/wi_1/xtbopt.sdf"), "runs/wi_1/xtbopt.sdf");
  for (const bad of [
    "",
    "../secret.txt",
    "runs/../../secret.txt",
    "/etc/passwd",
    "C:\\Windows\\win.ini",
    "runs\\foo.pdb",
    "runs/./foo.pdb",
    "bad\0.pdb",
  ]) {
    assert.throws(() => artifacts.assertSafeRelPath(bad));
  }
  assert.equal(artifacts.inferMolFormat("pose.mmcif"), "cif");
  assert.equal(artifacts.inferMolFormat("xtbopt.sdf"), "sdf");
  assert.equal(artifacts.inferMolFormat("complex.pdb"), "pdb");
});

test("D3 buildSandboxedMolHtml isolates scripts, strips CDNs, and escapes </script>", () => {
  const html = artifacts.buildSandboxedMolHtml({
    script3dmol: "window.$3Dmol={createViewer:function(){return {};}};</script>",
    structureText: "HEADER  </script><script>parent.approveGoalStep()</script>\nATOM      1  CA  ALA A   1       0.000   0.000   0.000\n",
    format: "pdb",
    label: "evil</script><img src=x onerror=alert(1)>.pdb",
    styleMode: "cartoon",
    colorScheme: "chain",
  });

  assert.match(html, /Content-Security-Policy/);
  assert.match(html, /default-src 'none'/);
  assert.match(html, /connect-src 'none'/);
  assert.doesNotMatch(html, /<script[^>]+src=/i);
  assert.doesNotMatch(html, /<\/script><script>/i);
  assert.ok(html.includes("\\u003c/script\\u003e"));
  assert.ok(html.includes("colorscheme: 'chain'"));
  assert.equal(html.includes("color: 'chain'"), false);
});

test("D3 parseDelimitedTable handles quoted CSV, TSV, and row caps", () => {
  const csv = 'name,score,note\n"pose,1",0.887,"ok ""best"""\npose2,0.512,low\npose3,0.400,drop\n';
  const tbl = artifacts.parseDelimitedTable(csv, ",", 2);
  assert.deepEqual(tbl.headers, ["name", "score", "note"]);
  assert.equal(tbl.rows.length, 2);
  assert.equal(tbl.totalRows, 3);
  assert.equal(tbl.truncated, true);
  assert.deepEqual(tbl.rows[0], ["pose,1", "0.887", 'ok "best"']);
});

test("D3 listArtifacts, readArtifact symlink confinement, and bundled 3Dmol asset loading", () => {
  const tempRoot = mkdtempSync(join(tmpdir(), "magnolia-d3-"));
  try {
    const laneDir = join(tempRoot, "opencode_cc_mem", "projects", "demo-lane");
    const runsDir = join(laneDir, "runs", "2026-12-07_dock_wi_abc");
    const fakePkgDir = join(tempRoot, "opencode_cc_mem", "router_runner");
    const outsideFile = join(tempRoot, "outside-secret.txt");
    mkdirSync(runsDir, { recursive: true });
    mkdirSync(fakePkgDir, { recursive: true });
    writeFileSync(outsideFile, "TOP_SECRET_OUTSIDE_LANE\n", "utf8");
    writeFileSync(
      join(fakePkgDir, "__init__.py"),
      "",
      "utf8",
    );
    writeFileSync(
      join(fakePkgDir, "front.py"),
      `import pathlib\ndef lane_project(_root, lane):\n    return pathlib.Path(${JSON.stringify(laneDir)})\n`,
      "utf8",
    );
    writeFileSync(join(runsDir, "docked.pdb"), "ATOM      1  CA  ALA A   1       1.000   2.000   3.000\n", "utf8");
    writeFileSync(join(runsDir, "metrics.csv"), "pose,score\n1,0.91\n", "utf8");
    writeFileSync(join(runsDir, "tiny.png"), Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]));
    writeFileSync(join(laneDir, ".env"), "API_TOKEN=secret\n", "utf8");
    writeFileSync(join(runsDir, "key.pem"), "PRIVATE KEY", "utf8");
    symlinkSync(outsideFile, join(runsDir, "escape.txt"));

    const listSpec = artifacts.buildListArtifactsSpec(
      { mode: "local", repoRoot: tempRoot, pythonBin: PYTHON_BIN },
      { lane: "demo-lane" },
    );
    const listOut = spawnSync(listSpec.command, listSpec.args, {
      cwd: listSpec.cwd,
      input: listSpec.stdinText,
      encoding: "utf8",
    });
    assert.equal(listOut.status, 0, listOut.stderr);
    const listed = artifacts.parseListArtifactsStdout(listOut.stdout);
    assert.equal(listed.ok, true);
    assert.ok(listed.artifacts.some((a) => a.relPath === "runs/2026-12-07_dock_wi_abc/docked.pdb" && a.category === "structure"));
    assert.ok(listed.artifacts.some((a) => a.relPath === "runs/2026-12-07_dock_wi_abc/tiny.png" && a.category === "image"));
    assert.equal(listed.artifacts.some((a) => a.name === "escape.txt"), false);
    assert.equal(listed.artifacts.some((a) => a.name === ".env"), false);
    assert.equal(listed.artifacts.some((a) => a.name === "key.pem"), false);

    // Valid structure read
    const readSpec = artifacts.buildReadArtifactSpec(
      { mode: "local", repoRoot: tempRoot, pythonBin: PYTHON_BIN },
      { lane: "demo-lane", relPath: "runs/2026-12-07_dock_wi_abc/docked.pdb" },
    );
    const readOut = spawnSync(readSpec.command, readSpec.args, {
      cwd: readSpec.cwd,
      input: readSpec.stdinText,
      encoding: "utf8",
    });
    assert.equal(readOut.status, 0, readOut.stderr);
    const readDoc = artifacts.parseReadArtifactStdout(readOut.stdout);
    assert.equal(readDoc.ok, true);
    assert.equal(readDoc.category, "structure");
    assert.equal(readDoc.encoding, "utf8");
    assert.match(readDoc.content, /ATOM\s+1\s+CA/);

    // Image base64 read
    const imgSpec = artifacts.buildReadArtifactSpec(
      { mode: "local", repoRoot: tempRoot, pythonBin: PYTHON_BIN },
      { lane: "demo-lane", relPath: "runs/2026-12-07_dock_wi_abc/tiny.png" },
    );
    const imgOut = spawnSync(imgSpec.command, imgSpec.args, {
      cwd: imgSpec.cwd,
      input: imgSpec.stdinText,
      encoding: "utf8",
    });
    const imgDoc = artifacts.parseReadArtifactStdout(imgOut.stdout);
    assert.equal(imgDoc.ok, true);
    assert.equal(imgDoc.encoding, "base64");
    assert.equal(imgDoc.mime, "image/png");

    // Symlink escape rejected inside Python probe
    const escSpec = artifacts.buildReadArtifactSpec(
      { mode: "local", repoRoot: tempRoot, pythonBin: PYTHON_BIN },
      { lane: "demo-lane", relPath: "runs/2026-12-07_dock_wi_abc/escape.txt" },
    );
    const escOut = spawnSync(escSpec.command, escSpec.args, {
      cwd: escSpec.cwd,
      input: escSpec.stdinText,
      encoding: "utf8",
    });
    const escDoc = artifacts.parseReadArtifactStdout(escOut.stdout);
    assert.equal(escDoc.ok, false);
    assert.match(escDoc.message, /escapes lane directory/);

    // Restricted / secret files (.env, .pem) rejected by ARTIFACT_READ_PY (S1)
    for (const secretRel of [".env", "runs/2026-12-07_dock_wi_abc/key.pem"]) {
      const secSpec = artifacts.buildReadArtifactSpec(
        { mode: "local", repoRoot: tempRoot, pythonBin: PYTHON_BIN },
        { lane: "demo-lane", relPath: secretRel },
      );
      const secOut = spawnSync(secSpec.command, secSpec.args, {
        cwd: secSpec.cwd,
        input: secSpec.stdinText,
        encoding: "utf8",
      });
      assert.equal(secOut.status, 0, secOut.stderr);
      const secDoc = artifacts.parseReadArtifactStdout(secOut.stdout);
      assert.equal(secDoc.ok, false);
      assert.match(secDoc.message, /unsupported or restricted/i);
    }

    // Real goal-pilot lane if present
    if (FRONT_ROOT !== REPO_ROOT && existsSync(`${FRONT_ROOT}/opencode_cc_mem/projects/goal-pilot`)) {
      const gpList = artifacts.buildListArtifactsSpec(
        { mode: "local", repoRoot: FRONT_ROOT, pythonBin: PYTHON_BIN },
        { lane: "goal-pilot" },
      );
      const gpRes = spawnSync(gpList.command, gpList.args, {
        cwd: gpList.cwd,
        input: gpList.stdinText,
        encoding: "utf8",
      });
      assert.equal(gpRes.status, 0, gpRes.stderr);
      const gpParsed = artifacts.parseListArtifactsStdout(gpRes.stdout);
      assert.equal(gpParsed.ok, true);
      assert.ok(gpParsed.artifacts.length > 0);
    }

    // Bundled 3Dmol asset exists locally
    assert.equal(existsSync(resolve(PLUGIN_ROOT, "assets", "3Dmol-min.js")), true);
  } finally {
    rmSync(tempRoot, { recursive: true, force: true });
  }
});
