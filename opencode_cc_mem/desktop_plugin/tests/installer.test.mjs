import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import {
  chmodSync,
  existsSync,
  lstatSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  readlinkSync,
  rmSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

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
const INSTALLER = resolve(PLUGIN_ROOT, "scripts", "install-magnolia-desktop.sh");

test("D5 install-magnolia-desktop.sh installs pinned v2.3.0 from tarball, links launcher, writes desktop entry, and passes --check", () => {
  const tempRoot = mkdtempSync(join(tmpdir(), "magnolia-d5-"));
  try {
    const fakeHome = join(tempRoot, "home");
    const fakeBinDir = join(fakeHome, ".local", "bin");
    const fakeAppsDir = join(fakeHome, ".local", "share", "applications");
    const fakeStateDir = join(tempRoot, "state");
    const fakeDbPath = join(tempRoot, "db", "opencode-v2.db");
    const fakeOpencodeBin = join(fakeHome, ".local", "share", "magnolia-v2", "bin", "opencode");

    // Prepare a synthetic magnolia repo if FRONT_ROOT isn't present in this environment.
    const fakeRepo = join(tempRoot, "repo");
    if (FRONT_ROOT === REPO_ROOT) {
      const codeDir = join(fakeRepo, "opencode_cc_mem");
      mkdirSync(join(codeDir, "router_runner"), { recursive: true });
      mkdirSync(join(codeDir, "projects", "front"), { recursive: true });
      writeFileSync(join(codeDir, "router_runner", "__init__.py"), "", "utf8");
      writeFileSync(join(codeDir, "router_runner", "front.py"), "def lane_project(_r, l): return None\n", "utf8");
      writeFileSync(join(codeDir, "opencode.json"), JSON.stringify({ mcp: {} }), "utf8");
    }
    const targetRepo = FRONT_ROOT !== REPO_ROOT ? FRONT_ROOT : fakeRepo;

    // 1) --help works
    const helpRes = spawnSync("bash", [INSTALLER, "--help"], { encoding: "utf8" });
    assert.equal(helpRes.status, 0, helpRes.stderr);
    assert.match(helpRes.stdout, /--opencode-tarball/);
    assert.match(helpRes.stdout, /--check/);

    // 2) Wrong opencode version (v1.x) is rejected cleanly
    const badBin = join(tempRoot, "bad-opencode");
    writeFileSync(badBin, "#!/bin/sh\necho 'opencode v1.9.0'\n", "utf8");
    chmodSync(badBin, 0o755);
    const badVerRes = spawnSync(
      "bash",
      [
        INSTALLER,
        "--repo-root",
        targetRepo,
        "--python",
        PYTHON_BIN,
        "--opencode-bin",
        badBin,
        "--no-build",
        "--no-win-sync",
        "--allow-nonmaster",
        "--check",
      ],
      { encoding: "utf8", env: { ...process.env, HOME: fakeHome } },
    );
    assert.notEqual(badVerRes.status, 0);
    assert.match(badVerRes.stderr, /expected v2\.3\.0/i);

    // 3) Create local tarball carrying fake opencode v2.3.0 binary
    const tarStage = join(tempRoot, "tar-stage");
    mkdirSync(tarStage, { recursive: true });
    const fakeOc = join(tarStage, "opencode");
    writeFileSync(fakeOc, "#!/bin/sh\necho 'opencode v2.3.0'\n", "utf8");
    chmodSync(fakeOc, 0o755);
    const tarball = join(tempRoot, "opencode-v2.3.0.tar.gz");
    const tarRes = spawnSync("tar", ["-czf", tarball, "-C", tarStage, "opencode"], { encoding: "utf8" });
    assert.equal(tarRes.status, 0, tarRes.stderr);

    // 4) --opencode-tarball + --dry-run succeeds without --skip-opencode and leaves disk clean
    const dryRes = spawnSync(
      "bash",
      [
        INSTALLER,
        "--repo-root",
        targetRepo,
        "--python",
        PYTHON_BIN,
        "--opencode-bin",
        fakeOpencodeBin,
        "--opencode-tarball",
        tarball,
        "--bin-dir",
        fakeBinDir,
        "--applications-dir",
        fakeAppsDir,
        "--state-dir",
        fakeStateDir,
        "--db",
        fakeDbPath,
        "--no-build",
        "--no-win-sync",
        "--desktop-entry",
        "--allow-nonmaster",
        "--dry-run",
      ],
      { encoding: "utf8", env: { ...process.env, HOME: fakeHome } },
    );
    assert.equal(dryRes.status, 0, `${dryRes.stdout}\n${dryRes.stderr}`);
    assert.match(dryRes.stdout, /launcher_link:/);
    assert.match(dryRes.stdout, /opencode_tarball:/);
    assert.equal(existsSync(fakeStateDir), false);
    assert.equal(existsSync(fakeAppsDir), false);

    // 4b) Wrong-version tarball is rejected BEFORE mutating existing OPENCODE_BIN
    const badTarStage = join(tempRoot, "bad-tar-stage");
    mkdirSync(badTarStage, { recursive: true });
    writeFileSync(join(badTarStage, "opencode"), "#!/bin/sh\necho 'opencode v1.9.0'\n", "utf8");
    chmodSync(join(badTarStage, "opencode"), 0o755);
    const badTarball = join(tempRoot, "opencode-v1.9.0.tar.gz");
    assert.equal(spawnSync("tar", ["-czf", badTarball, "-C", badTarStage, "opencode"]).status, 0);
    mkdirSync(dirname(fakeOpencodeBin), { recursive: true });
    const sentinel = "#!/bin/sh\necho 'sentinel'\n";
    writeFileSync(fakeOpencodeBin, sentinel, "utf8");
    chmodSync(fakeOpencodeBin, 0o755);
    const badTarRes = spawnSync(
      "bash",
      [
        INSTALLER,
        "--repo-root",
        targetRepo,
        "--python",
        PYTHON_BIN,
        "--opencode-bin",
        fakeOpencodeBin,
        "--opencode-tarball",
        badTarball,
        "--bin-dir",
        fakeBinDir,
        "--applications-dir",
        fakeAppsDir,
        "--state-dir",
        fakeStateDir,
        "--db",
        fakeDbPath,
        "--no-build",
        "--no-win-sync",
        "--allow-nonmaster",
      ],
      { encoding: "utf8", env: { ...process.env, HOME: fakeHome } },
    );
    assert.notEqual(badTarRes.status, 0);
    assert.match(badTarRes.stderr, /expected pinned v2\.3\.0/i);
    assert.equal(readFileSync(fakeOpencodeBin, "utf8"), sentinel);

    // 5) Full idempotent install (tarball extract + symlink + .desktop + configure-only)
    const runInstall = () =>
      spawnSync(
        "bash",
        [
          INSTALLER,
          "--repo-root",
          targetRepo,
          "--python",
          PYTHON_BIN,
          "--opencode-bin",
          fakeOpencodeBin,
          "--opencode-tarball",
          tarball,
          "--bin-dir",
          fakeBinDir,
          "--applications-dir",
          fakeAppsDir,
          "--state-dir",
          fakeStateDir,
          "--db",
          fakeDbPath,
          "--no-build",
          "--no-win-sync",
          "--desktop-entry",
          "--allow-nonmaster",
        ],
        { encoding: "utf8", env: { ...process.env, HOME: fakeHome } },
      );

    const first = runInstall();
    assert.equal(first.status, 0, `${first.stdout}\n${first.stderr}`);
    const second = runInstall();
    assert.equal(second.status, 0, `${second.stdout}\n${second.stderr}`);

    // Verify pinned opencode v2.3.0 extracted + symlinked (absolute target per S1)
    assert.equal(lstatSync(fakeOpencodeBin).isSymbolicLink(), true);
    const resolvedTarget = readlinkSync(fakeOpencodeBin);
    assert.equal(resolvedTarget.startsWith("/"), true);
    assert.match(resolvedTarget, /opencode-2\.3\.0\/opencode$/);

    // Verify launcher symlink
    const launcherLink = join(fakeBinDir, "magnolia-desktop");
    assert.equal(lstatSync(launcherLink).isSymbolicLink(), true);
    assert.ok(readlinkSync(launcherLink).endsWith("softwares/bin/magnolia-desktop"));

    // Verify Linux .desktop entry
    const desktopFile = join(fakeAppsDir, "magnolia-desktop.desktop");
    assert.equal(existsSync(desktopFile), true);
    const desktopTxt = readFileSync(desktopFile, "utf8");
    assert.match(desktopTxt, /^Name=Magnolia Desktop$/m);
    assert.match(desktopTxt, /^Terminal=false$/m);
    assert.ok(desktopTxt.includes(`"${launcherLink}"`));

    // Verify isolated serve config & password created with --configure-only
    const serveCfg = join(fakeStateDir, "opencode-serve.json");
    assert.equal(existsSync(serveCfg), true);
    const cfg = JSON.parse(readFileSync(serveCfg, "utf8"));
    assert.ok(Array.isArray(cfg.plugins) && cfg.plugins.length >= 1);
    assert.equal(existsSync(join(fakeStateDir, "opencode-server-password")), true);

    // 6) Read-only --check passes cleanly on installed state
    const chk = spawnSync(
      "bash",
      [
        INSTALLER,
        "--repo-root",
        targetRepo,
        "--python",
        PYTHON_BIN,
        "--opencode-bin",
        fakeOpencodeBin,
        "--bin-dir",
        fakeBinDir,
        "--no-build",
        "--no-win-sync",
        "--allow-nonmaster",
        "--check",
      ],
      { encoding: "utf8", env: { ...process.env, HOME: fakeHome } },
    );
    assert.equal(chk.status, 0, `${chk.stdout}\n${chk.stderr}`);
    assert.match(chk.stdout, /preflight check PASSED/);

    // 7) Verify Quickstart & Installer docs exist without personal /home paths
    const quickstart = readFileSync(resolve(PLUGIN_ROOT, "QUICKSTART.md"), "utf8");
    const readme = readFileSync(resolve(PLUGIN_ROOT, "README.md"), "utf8");
    const installerSrc = readFileSync(INSTALLER, "utf8");
    const psSrc = readFileSync(resolve(PLUGIN_ROOT, "scripts", "Install-MagnoliaDesktop.ps1"), "utf8");
    const personalPat = new RegExp("/home/" + "tjiang\\b");
    for (const [name, txt] of [
      ["QUICKSTART.md", quickstart],
      ["README.md", readme],
      ["install-magnolia-desktop.sh", installerSrc],
      ["Install-MagnoliaDesktop.ps1", psSrc],
    ]) {
      assert.equal(personalPat.test(txt), false, `personal path leaked in ${name}`);
    }
  } finally {
    rmSync(tempRoot, { recursive: true, force: true });
  }
});
