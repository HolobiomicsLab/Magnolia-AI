import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import {
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  symlinkSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import test from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";

const TESTS_DIR = dirname(fileURLToPath(import.meta.url));
const PLUGIN_ROOT = resolve(TESTS_DIR, "..");
const LAUNCHER = resolve(PLUGIN_ROOT, "..", "softwares", "bin", "magnolia-desktop");

function setupFakeRepo(baseDir, { branch = "master", includeFrontConfig = true } = {}) {
  const repo = join(baseDir, "repo");
  const codeDir = join(repo, "opencode_cc_mem");
  const frontDir = join(codeDir, "projects", "front");
  const pluginDir = join(codeDir, "desktop_plugin", "dist");
  mkdirSync(frontDir, { recursive: true });
  mkdirSync(pluginDir, { recursive: true });
  writeFileSync(join(pluginDir, "gui-experimental.cjs"), "// stub\n", "utf8");

  writeFileSync(
    join(codeDir, "opencode.json.template"),
    JSON.stringify(
      {
        $schema: "https://opencode.ai/config.json",
        tools: { bash: false },
        permission: { external_directory: { "~/repos/**": "allow" } },
        plugin: ["legacy.ts"],
        instructions: ["AGENTS.md"],
        mcp: {
          "compchem-tools": {
            type: "remote",
            url: "http://127.0.0.1:@@COMPCHEM_TOOLS_PORT@@/mcp",
            timeout: 660000,
            enabled: true,
          },
          "compchem-memory": {
            type: "local",
            command: ["@@PYTHON@@", "-m", "compchem_memory.server"],
            timeout: 660000,
            enabled: false,
            environment: {
              MAGNOLIA_ROOT: "@@MAGNOLIA_ROOT@@",
              MAGNOLIA_PROJECT_DIR: "@@MAGNOLIA_ROOT@@/opencode_cc_mem/projects/@@PROJECT@@",
            },
          },
        },
      },
      null,
      2,
    ),
    "utf8",
  );

  // Put a stale demo_project config at opencode_cc_mem/opencode.json to ensure it never leaks.
  writeFileSync(
    join(codeDir, "opencode.json"),
    JSON.stringify({
      mcp: {
        servers: {
          "compchem-memory": {
            environment: { MAGNOLIA_PROJECT_DIR: "/wrong/projects/demo_project" },
          },
        },
      },
    }),
    "utf8",
  );

  if (includeFrontConfig) {
    writeFileSync(
      join(frontDir, "opencode.json"),
      JSON.stringify(
        {
          $schema: "https://opencode.ai/config.json",
          tools: { bash: false },
          plugin: ["legacy.ts"],
          instructions: ["AGENTS.md"],
          mcp: {
            "compchem-tools": {
              type: "remote",
              url: "http://127.0.0.1:8001/mcp",
              timeout: 660000,
              enabled: true,
            },
            "compchem-memory": {
              type: "local",
              command: ["/stale/venv/python3", "-m", "compchem_memory.server"],
              enabled: true,
              environment: {
                MAGNOLIA_ROOT: "/stale/root",
                MAGNOLIA_PROJECT_DIR: "/stale/root/projects/demo_project",
              },
            },
            perspicacite: {
              type: "remote",
              url: "http://localhost:8000/mcp",
              enabled: true,
            },
          },
        },
        null,
        2,
      ),
      "utf8",
    );
  }

  spawnSync("git", ["init", "-b", branch], { cwd: repo, encoding: "utf8" });
  return repo;
}

function parseRenderedConfig(stdout) {
  const marker = "rendered_config:\n";
  const idx = stdout.indexOf(marker);
  assert.notEqual(idx, -1, `Expected rendered_config in stdout:\n${stdout}`);
  return JSON.parse(stdout.slice(idx + marker.length));
}

test("magnolia-desktop enforces v2 DB isolation, input validation, v1->v2 translation, and dry-run hygiene", () => {
  const root = mkdtempSync(join(tmpdir(), "magnolia-desktop-test-"));
  try {
    const repo = setupFakeRepo(root, { branch: "exp/feature" });
    const stateDir = join(root, "state");

    // 1) Refuses v1 opencode.db, empty --db, and symlinks pointing to opencode.db.
    const symlinkDb = join(root, "alias-v2.db");
    symlinkSync(join(root, "opencode.db"), symlinkDb);
    for (const badDb of [join(root, "opencode.db"), "", symlinkDb]) {
      const dbRes = spawnSync(
        "bash",
        [
          LAUNCHER,
          "--repo-root",
          repo,
          "--python",
          "python3",
          "--db",
          badDb,
          "--state-dir",
          stateDir,
          "--allow-nonmaster",
          "--dry-run",
        ],
        { encoding: "utf8" },
      );
      assert.notEqual(dbRes.status, 0);
      assert.match(dbRes.stderr, /database path/i);
    }

    // 2) Refuses invalid project names, invalid ports, and extra positional args.
    for (const badArgs of [
      ["--project", "front/"],
      ["--project", "../etc"],
      ["--port", "0"],
      ["--port", "70000"],
      ["--port", "abc"],
      ["front", "extra"],
    ]) {
      const badRes = spawnSync(
        "bash",
        [LAUNCHER, "--repo-root", repo, "--python", "python3", ...badArgs],
        { encoding: "utf8" },
      );
      assert.notEqual(badRes.status, 0);
    }

    // 3) Refuses non-master branch without --allow-nonmaster.
    const branchRes = spawnSync(
      "bash",
      [
        LAUNCHER,
        "--repo-root",
        repo,
        "--python",
        "python3",
        "--db",
        join(root, "opencode-v2.db"),
        "--state-dir",
        stateDir,
        "--dry-run",
      ],
      { encoding: "utf8", env: { ...process.env, MAGNOLIA_ALLOW_NONMASTER: "0" } },
    );
    assert.notEqual(branchRes.status, 0);
    assert.match(branchRes.stderr, /not master/);

    // 4) --dry-run does not mutate $STATE_DIR, merges partial NO_PROXY, and translates v1->v2 safely.
    const okRes = spawnSync(
      "bash",
      [
        LAUNCHER,
        "--repo-root",
        repo,
        "--python",
        "python3",
        "--db",
        join(root, "opencode-v2.db"),
        "--state-dir",
        stateDir,
        "--serve",
        "--allow-nonmaster",
        "--dry-run",
      ],
      {
        encoding: "utf8",
        env: {
          ...process.env,
          HTTPS_PROXY: "http://127.0.0.1:7890",
          NO_PROXY: "api.kimi.com",
          no_proxy: "",
          OPENCODE_SERVER_PASSWORD: "",
          WSL_DISTRO_NAME: "Ubuntu",
        },
      },
    );
    assert.equal(okRes.status, 0, okRes.stderr);
    assert.equal(existsSync(stateDir), false, "--dry-run must not write stateDir");
    assert.match(okRes.stdout, /mode:\s+serve/);
    assert.match(okRes.stdout, /project:\s+front/);
    assert.match(okRes.stdout, /no_proxy:\s+api\.kimi\.com,\.kimi\.com,127\.0\.0\.1,localhost/);

    const rendered = parseRenderedConfig(okRes.stdout);
    assert.equal("plugin" in rendered, false);
    assert.equal("instructions" in rendered, false);
    assert.equal("tools" in rendered, false);
    assert.deepEqual(rendered.permissions, [
      { action: "shell", resource: "*", effect: "deny" },
    ]);
    assert.equal(rendered.mcp.servers["compchem-memory"].disabled, false);
    const expectedPy = spawnSync("bash", ["-c", "command -v python3"], {
      encoding: "utf8",
    }).stdout.trim();
    assert.equal(rendered.mcp.servers["compchem-memory"].command[0], expectedPy);
    assert.equal(
      rendered.mcp.servers["compchem-memory"].environment.MAGNOLIA_PROJECT_DIR,
      join(repo, "opencode_cc_mem", "projects", "front"),
    );
    assert.equal(
      rendered.plugins[0].package,
      pathToFileURL(join(repo, "opencode_cc_mem", "desktop_plugin")).href,
    );
    assert.equal(
      rendered.plugins[0].options.serveConfigPath,
      join(stateDir, "opencode-serve.json"),
    );
    assert.match(
      rendered.mcp.servers["compchem-tools"].url,
      /^http:\/\/127\.0\.0\.1:82\d{2}\/mcp$/,
    );

    // 5) When projects/front/opencode.json is absent, renders from template without leaking demo_project.
    const repoNoFrontCfg = setupFakeRepo(join(root, "nofc"), {
      branch: "master",
      includeFrontConfig: false,
    });
    const noFcRes = spawnSync(
      "bash",
      [
        LAUNCHER,
        "--repo-root",
        repoNoFrontCfg,
        "--python",
        "python3",
        "--db",
        join(root, "opencode-v2.db"),
        "--state-dir",
        stateDir,
        "--dry-run",
      ],
      { encoding: "utf8" },
    );
    assert.equal(noFcRes.status, 0, noFcRes.stderr);
    const tplRendered = parseRenderedConfig(noFcRes.stdout);
    assert.equal(
      tplRendered.mcp.servers["compchem-memory"].environment.MAGNOLIA_PROJECT_DIR,
      join(repoNoFrontCfg, "opencode_cc_mem", "projects", "front"),
    );
    assert.deepEqual(tplRendered.permissions, [
      { action: "edit", resource: "~/repos/**", effect: "allow" },
      { action: "shell", resource: "*", effect: "deny" },
    ]);

    // 6) Rejects opencode v1.2.0 binary (version check must not match *2.* in minor version).
    const fakeBinDir = join(root, "bin");
    mkdirSync(fakeBinDir, { recursive: true });
    const fakeOpencode = join(fakeBinDir, "opencode");
    writeFileSync(fakeOpencode, "#!/usr/bin/env bash\necho 'opencode v1.2.0'\n", {
      mode: 0o755,
    });
    const verRes = spawnSync(
      "bash",
      [
        LAUNCHER,
        "--repo-root",
        repo,
        "--python",
        "python3",
        "--db",
        join(root, "opencode-v2.db"),
        "--state-dir",
        stateDir,
        "--allow-nonmaster",
        "--skip-daemons",
      ],
      {
        encoding: "utf8",
        env: { ...process.env, OPENCODE_BIN: fakeOpencode },
      },
    );
    assert.notEqual(verRes.status, 0);
    assert.match(verRes.stderr, /expected opencode v2\.x/);

    // 7) Live non-dry-run path writes opencode-serve.json atomically and records port-scoped pidfile.
    const fakeOpencodeV2 = join(fakeBinDir, "opencode-v2");
    writeFileSync(
      fakeOpencodeV2,
      `#!/usr/bin/env bash
if [ "$1" = "--version" ]; then echo 'opencode v2.3.0'; exit 0; fi
echo "SERVE_OK:$OPENCODE_CONFIG"
echo "PIDFILE:$(cat "${join(stateDir, "serve-19496.pid")}"):$$"
`,
      { mode: 0o755 },
    );
    const liveRes = spawnSync(
      "bash",
      [
        LAUNCHER,
        "--repo-root",
        repo,
        "--python",
        "python3",
        "--db",
        join(root, "opencode-v2.db"),
        "--state-dir",
        stateDir,
        "--port",
        "19496",
        "--serve",
        "--allow-nonmaster",
        "--skip-daemons",
      ],
      {
        encoding: "utf8",
        env: { ...process.env, OPENCODE_BIN: fakeOpencodeV2 },
      },
    );
    assert.equal(liveRes.status, 0, liveRes.stderr);
    const writtenServeCfgPath = join(stateDir, "opencode-serve.json");
    assert.match(liveRes.stdout, new RegExp(`SERVE_OK:${writtenServeCfgPath.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}`));
    assert.match(liveRes.stdout, /PIDFILE:(\d+):\1/);
    const writtenServeCfg = JSON.parse(readFileSync(writtenServeCfgPath, "utf8"));
    assert.equal(writtenServeCfg.plugins[0].options.serveConfigPath, writtenServeCfgPath);

    // Stopping another port (:19497) leaves serve-19496.pid and live tools daemons untouched.
    const stopOther = spawnSync(
      "bash",
      [LAUNCHER, "--repo-root", repo, "--state-dir", stateDir, "--port", "19497", "--skip-daemons", "--stop"],
      {
        encoding: "utf8",
        env: { ...process.env, COMPCHEM_TOOLS_PORT: "19498" },
      },
    );
    assert.equal(stopOther.status, 0, stopOther.stderr);
    assert.equal(existsSync(join(stateDir, "serve-19496.pid")), true);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});
