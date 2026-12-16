import assert from "node:assert/strict";
import { createServer } from "node:http";
import { mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";

import { buildTargetCommand, runCommandSpec } from "../dist/bridge.js";
import {
  classifyWorkspace,
  HEALTH_BOOTSTRAP_EXPR,
  HEALTH_PROBE_B64,
  HEALTH_PROBE_PY,
  parseHealthProbeStdout,
} from "../dist/health.js";

test("HEALTH_PROBE_PY stays strictly ASCII so btoa() never throws", () => {
  assert.match(HEALTH_PROBE_PY, /^[\x00-\x7f]*$/);
});

test("classifyWorkspace handles Front Desk, lanes, .. traversal, /, symlinks, and WSL UNC", () => {
  const root = "/home/user/project_magnolia";
  assert.deepEqual(
    classifyWorkspace(root, "/home/user/project_magnolia/opencode_cc_mem/projects/front"),
    { workspaceMode: "front", workspaceLabel: "Front Desk", project: "front" },
  );
  assert.deepEqual(
    classifyWorkspace(
      root,
      "//wsl.localhost/Ubuntu/home/user/project_magnolia/opencode_cc_mem/projects/front/sub",
    ),
    { workspaceMode: "front", workspaceLabel: "Front Desk", project: "front" },
  );
  assert.deepEqual(
    classifyWorkspace(
      root,
      "/home/user/project_magnolia/opencode_cc_mem/projects/front/../xiulian",
    ),
    { workspaceMode: "lane", workspaceLabel: "Dev: xiulian", project: "xiulian" },
  );
  assert.deepEqual(
    classifyWorkspace("", "/home/user/project_magnolia-data/projects/xiulian/sub"),
    { workspaceMode: "lane", workspaceLabel: "Dev: xiulian", project: "xiulian" },
  );
  assert.deepEqual(classifyWorkspace(root, "/"), {
    workspaceMode: "outside",
    workspaceLabel: "Dev Mode",
    project: "",
  });
  assert.deepEqual(classifyWorkspace(root, "/tmp/scratch"), {
    workspaceMode: "outside",
    workspaceLabel: "Dev Mode",
    project: "",
  });
  assert.deepEqual(classifyWorkspace(root, ""), {
    workspaceMode: "outside",
    workspaceLabel: "No Session",
    project: "",
  });
});

test("parseHealthProbeStdout validates and normalizes probe JSON", () => {
  assert.throws(() => parseHealthProbeStdout("", "/srv/mag"), /empty stdout/);
  assert.throws(() => parseHealthProbeStdout("{not-json", "/srv/mag"), SyntaxError);
  const res = parseHealthProbeStdout(
    JSON.stringify({
      checkedAt: "2026-12-06T18:00:00+00:00",
      tools: { state: "up", label: "Tools", detail: "HTTP 200" },
      memory: { state: "disabled", label: "Memory", detail: "Disabled" },
      perspicacite: { state: "down", label: "Perspicacite", detail: "Refused" },
      cluster: { state: "na", label: "Cluster", detail: "Not configured" },
    }),
    "/srv/mag",
    "/srv/mag/opencode_cc_mem/projects/front",
  );
  assert.equal(res.ok, true);
  assert.equal(res.workspaceMode, "front");
  assert.equal(res.workspaceLabel, "Front Desk");
  assert.equal(res.tools.state, "up");
  assert.equal(res.memory.state, "disabled");
  assert.equal(res.perspicacite.state, "down");
  assert.equal(res.cluster.state, "na");
});

test("health probe Python payload handles HTTP 200/503, serveConfigPath, SSRF block, symlinks, and missing config", async () => {
  const scratch = mkdtempSync(join(tmpdir(), "magnolia-health-test-"));
  const healthyServer = createServer((req, res) => {
    const headerDir = String(req.headers["x-magnolia-project-dir"] || "");
    const ok =
      req.url === "/api/health" ||
      req.url === "/p/front/health" ||
      (req.url === "/health" && headerDir.endsWith("/projects/front"));
    res.writeHead(ok ? 200 : req.url === "/health" ? 400 : 404, {
      "Content-Type": "application/json",
    });
    res.end(JSON.stringify({ status: ok ? "healthy" : "error" }));
  });
  const failingServer = createServer((_req, res) => {
    res.writeHead(503, { "Content-Type": "application/json" });
    res.end(JSON.stringify({ status: "unhealthy" }));
  });

  await new Promise((r) => healthyServer.listen(0, "127.0.0.1", r));
  await new Promise((r) => failingServer.listen(0, "127.0.0.1", r));
  const okPort = healthyServer.address().port;
  const badPort = failingServer.address().port;

  try {
    const repo = join(scratch, "repo");
    const codeRoot = join(repo, "opencode_cc_mem");
    const frontDir = join(codeRoot, "projects", "front");
    const extLane = join(scratch, "external_xiulian");
    const fakeMemPkg = join(codeRoot, "mcp-servers", "compchem-memory", "src", "compchem_memory");
    mkdirSync(join(frontDir, ".magnolia"), { recursive: true });
    mkdirSync(join(extLane, ".magnolia"), { recursive: true });
    symlinkSync(extLane, join(codeRoot, "projects", "xiulian"));
    mkdirSync(fakeMemPkg, { recursive: true });
    writeFileSync(join(fakeMemPkg, "__init__.py"), "", "utf8");

    // Fallback root opencode.json points to wrong/down port to verify serveConfigPath wins.
    writeFileSync(
      join(codeRoot, "opencode.json"),
      JSON.stringify({
        mcp: {
          servers: {
            "compchem-tools": { type: "remote", url: `http://127.0.0.1:${badPort}/mcp` },
          },
        },
      }),
      "utf8",
    );

    const serveCfg = join(scratch, "opencode-serve.json");
    writeFileSync(
      serveCfg,
      JSON.stringify({
        mcp: {
          servers: {
            "compchem-tools": {
              type: "remote",
              url: `http://127.0.0.1:${okPort}/mcp`,
              headers: { "X-Magnolia-Project-Dir": join(codeRoot, "projects", "front") },
              disabled: false,
            },
            "compchem-memory": {
              type: "local",
              command: ["python3", "-m", "compchem_memory.server"],
              disabled: false,
              environment: {
                MAGNOLIA_PROJECT_DIR: frontDir,
                MAGNOLIA_MEMORY_MODEL: "deepseek-v4-flash",
              },
            },
            perspicacite: {
              type: "remote",
              url: `http://127.0.0.1:${okPort}/mcp`,
              disabled: false,
            },
          },
        },
      }),
      "utf8",
    );

    // 1) Healthy via serveConfigPath even with no session_dir/opencode.json.
    const spec1 = buildTargetCommand(
      { mode: "local", repoRoot: repo, pythonBin: "python3" },
      ["python3", "-c", HEALTH_BOOTSTRAP_EXPR, HEALTH_PROBE_B64, frontDir, serveCfg],
      { requirePty: false },
    );
    spec1.env = {
      ...process.env,
      HPC_TUNNEL_ENV: join(scratch, "no-tunnel.env"),
      MAGNOLIA_CLUSTER_PORT: "1",
    };
    const run1 = await runCommandSpec(spec1);
    assert.equal(run1.exitCode, 0, run1.stderr);
    const parsed1 = parseHealthProbeStdout(run1.stdout, repo, frontDir);
    assert.equal(parsed1.ok, true);
    assert.equal(parsed1.tools.state, "up");
    assert.equal(parsed1.memory.state, "up");
    assert.match(parsed1.memory.detail, /deepseek-v4-flash/);
    assert.equal(parsed1.perspicacite.state, "up");
    assert.equal(parsed1.cluster.state, "na");

    // 1a) A WSL UNC session directory (Desktop on Windows) is normalized to POSIX,
    //     so the project's opencode.json is found and both MCP entries load. A
    //     normal POSIX path still works unchanged.
    writeFileSync(
      join(frontDir, "opencode.json"),
      JSON.stringify({
        mcp: {
          servers: {
            "compchem-tools": {
              type: "remote",
              url: `http://127.0.0.1:${okPort}/mcp`,
              headers: { "X-Magnolia-Project-Dir": frontDir },
              disabled: false,
            },
            "compchem-memory": {
              type: "local",
              command: ["python3", "-m", "compchem_memory.server"],
              disabled: false,
              environment: {
                MAGNOLIA_PROJECT_DIR: frontDir,
                MAGNOLIA_MEMORY_MODEL: "deepseek-v4-flash",
              },
            },
          },
        },
      }),
      "utf8",
    );
    const emptyServeCfg = join(scratch, "opencode-serve-empty.json");
    writeFileSync(emptyServeCfg, JSON.stringify({ mcp: { servers: {} } }), "utf8");
    for (const sessionDir of [
      frontDir,
      `//wsl.localhost/Ubuntu${frontDir}`,
      `\\\\wsl$\\Ubuntu${frontDir.replace(/\//g, "\\")}`,
    ]) {
      const specUnc = buildTargetCommand(
        { mode: "local", repoRoot: repo, pythonBin: "python3" },
        ["python3", "-c", HEALTH_BOOTSTRAP_EXPR, HEALTH_PROBE_B64, sessionDir, emptyServeCfg],
        { requirePty: false },
      );
      specUnc.env = { ...process.env, HPC_TUNNEL_ENV: join(scratch, "no-tunnel.env") };
      const runUnc = await runCommandSpec(specUnc);
      assert.equal(runUnc.exitCode, 0, runUnc.stderr);
      const parsedUnc = parseHealthProbeStdout(runUnc.stdout, repo, sessionDir);
      assert.equal(parsedUnc.workspaceMode, "front", sessionDir);
      assert.equal(parsedUnc.tools.state, "up", sessionDir);
      assert.equal(parsedUnc.memory.state, "up", sessionDir);
    }

    // 1b) Shared daemon health sends the exact configured header to GET /health;
    //     a foreign path whose basename matches a valid project (front) is 400 -> down.
    writeFileSync(
      join(frontDir, "opencode.json"),
      JSON.stringify({
        mcp: {
          servers: {
            "compchem-tools": {
              type: "remote",
              url: `http://127.0.0.1:${okPort}/mcp`,
              headers: { "X-Magnolia-Project-Dir": "/tmp/other/front" },
              disabled: false,
            },
          },
        },
      }),
      "utf8",
    );
    const specShared = buildTargetCommand(
      { mode: "local", repoRoot: repo, pythonBin: "python3" },
      ["python3", "-c", HEALTH_BOOTSTRAP_EXPR, HEALTH_PROBE_B64, frontDir, serveCfg],
      { requirePty: false },
    );
    specShared.env = { ...process.env, HPC_TUNNEL_ENV: join(scratch, "no-tunnel.env") };
    const runShared = await runCommandSpec(specShared);
    assert.equal(runShared.exitCode, 0, runShared.stderr);
    const parsedShared = parseHealthProbeStdout(runShared.stdout, repo, frontDir);
    assert.equal(parsedShared.tools.state, "down");
    assert.match(parsedShared.tools.detail, /HTTP 400/);

    // 2) Without serveConfigPath, symlinked external lane resolves workspaceLabel via
    //    Python realpath match, and non-loopback/file:// SSRF URLs + HTTP 503 are marked down.
    //    Also verify HTTP 503 on /api/health is NOT masked if /mcp returns HTTP 405:
    //    splitHealthServer returns 503 on /api/health and 405 on /mcp.
    const splitHealthServer = createServer((req, res) => {
      if (req.url === "/api/health") {
        res.writeHead(503, { "Content-Type": "application/json" });
        res.end(JSON.stringify({ status: "unhealthy" }));
      } else {
        res.writeHead(405, { "Content-Type": "application/json" });
        res.end(JSON.stringify({ error: "Method Not Allowed" }));
      }
    });
    await new Promise((r) => splitHealthServer.listen(0, "127.0.0.1", r));
    const splitPort = splitHealthServer.address().port;

    try {
      writeFileSync(
        join(extLane, "opencode.json"),
        JSON.stringify({
          mcp: {
            servers: {
              "compchem-tools": { type: "remote", url: "file:///etc/passwd" },
              perspicacite: { type: "remote", url: `http://127.0.0.1:${splitPort}/mcp` },
            },
          },
        }),
        "utf8",
      );
      const tunFile = join(scratch, "hpc_tunnel.env");
      writeFileSync(tunFile, "HPC_VPN_SERVER=vpn.example\n", "utf8");
      const xdgState = join(scratch, "xdg-state");
      const spec2 = buildTargetCommand(
        { mode: "local", repoRoot: repo, pythonBin: "python3" },
        ["python3", "-c", HEALTH_BOOTSTRAP_EXPR, HEALTH_PROBE_B64, extLane, ""],
        { requirePty: false },
      );
      spec2.env = { ...process.env, HPC_TUNNEL_ENV: tunFile, XDG_STATE_HOME: xdgState };
      const run2 = await runCommandSpec(spec2);
      assert.equal(run2.exitCode, 0, run2.stderr);
      const parsed2 = parseHealthProbeStdout(run2.stdout, repo, extLane);
      assert.equal(parsed2.workspaceMode, "lane");
      assert.equal(parsed2.workspaceLabel, "Dev: xiulian");
      assert.equal(parsed2.tools.state, "down");
      assert.match(parsed2.tools.detail, /blocked non-loopback\/scheme URL/);
      assert.equal(parsed2.memory.state, "na");
      assert.equal(parsed2.perspicacite.state, "down");
      assert.match(parsed2.perspicacite.detail, /HTTP 503/);
      assert.ok(["up", "down"].includes(parsed2.cluster.state));
    } finally {
      await new Promise((r) => splitHealthServer.close(r));
    }

    // 3) An untrusted opencode.json outside projects/ is ignored. With no trusted
    //    config, the probe reports na, not a fallback to another project.
    const xdgState = join(scratch, "xdg-state");
    const badCfgDir = join(scratch, "untrusted");
    mkdirSync(badCfgDir, { recursive: true });
    writeFileSync(
      join(badCfgDir, "opencode.json"),
      JSON.stringify({
        mcp: {
          servers: {
            "compchem-tools": { type: "remote", url: `http://127.0.0.1:${okPort}/mcp` },
          },
        },
      }),
      "utf8",
    );
    const spec3 = buildTargetCommand(
      { mode: "local", repoRoot: repo, pythonBin: "python3" },
      ["python3", "-c", HEALTH_BOOTSTRAP_EXPR, HEALTH_PROBE_B64, badCfgDir, ""],
      { requirePty: false },
    );
    spec3.env = { ...process.env, HPC_TUNNEL_ENV: join(scratch, "no-tunnel.env"), XDG_STATE_HOME: xdgState };
    const run3 = await runCommandSpec(spec3);
    assert.equal(run3.exitCode, 0, run3.stderr);
    const raw3 = JSON.parse(run3.stdout.trim().split(/\r?\n/).pop());
    const parsed3 = parseHealthProbeStdout(run3.stdout, repo, badCfgDir);
    assert.equal(parsed3.workspaceMode, "outside");
    assert.equal(parsed3.tools.state, "na");
    assert.equal(raw3.configPath, "");

    // 4) The session project's opencode.json wins over the serve skeleton.
    writeFileSync(
      join(frontDir, "opencode.json"),
      JSON.stringify({
        mcp: {
          servers: {
            "compchem-tools": { type: "remote", url: `http://127.0.0.1:${badPort}/mcp` },
          },
        },
      }),
      "utf8",
    );
    const specOverride = buildTargetCommand(
      { mode: "local", repoRoot: repo, pythonBin: "python3" },
      ["python3", "-c", HEALTH_BOOTSTRAP_EXPR, HEALTH_PROBE_B64, frontDir, serveCfg],
      { requirePty: false },
    );
    specOverride.env = { ...process.env, HPC_TUNNEL_ENV: join(scratch, "no-tunnel.env"), XDG_STATE_HOME: xdgState };
    const runOverride = await runCommandSpec(specOverride);
    assert.equal(runOverride.exitCode, 0, runOverride.stderr);
    const rawOverride = JSON.parse(runOverride.stdout.trim().split(/\r?\n/).pop());
    const parsedOverride = parseHealthProbeStdout(runOverride.stdout, repo, frontDir);
    assert.equal(parsedOverride.tools.state, "down");
    assert.equal(rawOverride.configPath, join(frontDir, "opencode.json"));

    // 5) A canonical repo-root session is outside any Magnolia project; the old
    //    MAGNOLIA_PROJECT_DIR fallback is gone, so the workspace and memory are not guessed.
    const canonicalRepo = join(scratch, "canonical_repo");
    const wtRoot = join(scratch, "wt_front");
    const wtCodeRoot = join(wtRoot, "opencode_cc_mem");
    const wtFrontDir = join(wtCodeRoot, "projects", "front");
    const wtMemPkg = join(wtCodeRoot, "mcp-servers", "compchem-memory", "src", "compchem_memory");
    const wtGitDir = join(canonicalRepo, ".git", "worktrees", "wt_front");
    mkdirSync(wtGitDir, { recursive: true });
    mkdirSync(join(wtFrontDir, ".magnolia"), { recursive: true });
    mkdirSync(wtMemPkg, { recursive: true });
    writeFileSync(join(wtMemPkg, "__init__.py"), "", "utf8");
    writeFileSync(join(wtGitDir, "commondir"), "../..\n", "utf8");
    writeFileSync(join(wtRoot, ".git"), `gitdir: ${wtGitDir}\n`, "utf8");

    const wtServeCfg = join(scratch, "wt-serve.json");
    writeFileSync(
      wtServeCfg,
      JSON.stringify({
        mcp: {
          servers: {
            "compchem-tools": { type: "remote", url: `http://127.0.0.1:${okPort}/mcp` },
            "compchem-memory": {
              type: "local",
              command: ["python3", "-m", "compchem_memory.server"],
              environment: { MAGNOLIA_PROJECT_DIR: wtFrontDir },
            },
          },
        },
      }),
      "utf8",
    );
    const specCollapsed = buildTargetCommand(
      { mode: "local", repoRoot: wtRoot, pythonBin: "python3" },
      ["python3", "-c", HEALTH_BOOTSTRAP_EXPR, HEALTH_PROBE_B64, canonicalRepo, wtServeCfg],
      { requirePty: false },
    );
    specCollapsed.env = { ...process.env, HPC_TUNNEL_ENV: join(scratch, "no-tunnel.env"), XDG_STATE_HOME: xdgState };
    const runCollapsed = await runCommandSpec(specCollapsed);
    assert.equal(runCollapsed.exitCode, 0, runCollapsed.stderr);
    const parsedCollapsed = parseHealthProbeStdout(runCollapsed.stdout, wtRoot, canonicalRepo);
    assert.equal(parsedCollapsed.workspaceMode, "outside");
    assert.equal(parsedCollapsed.workspaceLabel, "Dev Mode");
    assert.equal(parsedCollapsed.memory.state, "na");

    // 6) Different worktree NOT in canonical repo roots of wtRoot stays outside (Dev Mode).
    const otherWt = join(scratch, "other_worktree");
    mkdirSync(otherWt, { recursive: true });
    const specOtherWt = buildTargetCommand(
      { mode: "local", repoRoot: wtRoot, pythonBin: "python3" },
      ["python3", "-c", HEALTH_BOOTSTRAP_EXPR, HEALTH_PROBE_B64, otherWt, wtServeCfg],
      { requirePty: false },
    );
    specOtherWt.env = { ...process.env, HPC_TUNNEL_ENV: join(scratch, "no-tunnel.env"), XDG_STATE_HOME: xdgState };
    const runOtherWt = await runCommandSpec(specOtherWt);
    assert.equal(runOtherWt.exitCode, 0, runOtherWt.stderr);
    const parsedOtherWt = parseHealthProbeStdout(runOtherWt.stdout, wtRoot, otherWt);
    assert.equal(parsedOtherWt.workspaceMode, "outside");
    assert.equal(parsedOtherWt.workspaceLabel, "Dev Mode");
  } finally {
    await new Promise((r) => healthyServer.close(r));
    await new Promise((r) => failingServer.close(r));
    rmSync(scratch, { recursive: true, force: true });
  }
});
