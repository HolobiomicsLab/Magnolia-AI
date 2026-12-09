import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, statSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import test from "node:test";
import { pathToFileURL, fileURLToPath } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const PLUGIN_ROOT = resolve(__dirname, "..");
const VENV_PYTHON = resolve(PLUGIN_ROOT, "..", "..", ".venv", "bin", "python3");
const PYTHON_BIN = existsSync(VENV_PYTHON) ? VENV_PYTHON : "python3";
const MEM_SRC = resolve(PLUGIN_ROOT, "..", "mcp-servers", "compchem-memory", "src");

const settings = await import(
  pathToFileURL(resolve(PLUGIN_ROOT, "dist", "settings.js")).href
);
const notebook = await import(
  pathToFileURL(resolve(PLUGIN_ROOT, "dist", "notebook.js")).href
);

function tempRepo() {
  const root = mkdtempSync(join(tmpdir(), "magnolia-settings-"));
  mkdirSync(join(root, "opencode_cc_mem", ".magnolia"), { recursive: true });
  return root;
}

function sideFile(root) {
  return join(root, "opencode_cc_mem", ".magnolia", "llm-setup.json");
}

function run(spec, env = {}) {
  return spawnSync(spec.command, spec.args, {
    input: spec.stdinText,
    encoding: "utf8",
    env: { ...process.env, ...env },
  });
}

function runMode(root, mode, payload, env = {}) {
  return spawnSync(PYTHON_BIN, ["-", "settings", root, mode, JSON.stringify(payload)], {
    input: settings.MODEL_SETTINGS_PY,
    encoding: "utf8",
    env: { ...process.env, PYTHONPATH: MEM_SRC, ...env },
  });
}

test("model settings probe is ASCII and its specs carry the mode", () => {
  assert.equal(/^[\x00-\x7f]*$/.test(settings.MODEL_SETTINGS_PY), true);
  const target = { mode: "local", repoRoot: "/tmp/repo", pythonBin: PYTHON_BIN };
  assert.deepEqual(settings.buildGetModelSettingsSpec(target).args.slice(-2), ["get", ""]);
  const setSpec = settings.buildSetModelSettingsSpec(target, {
    mainModel: "opencode-go/deepseek-v4.1-flash",
    verify: false,
  });
  assert.equal(setSpec.args[setSpec.args.length - 2], "set");
  assert.match(setSpec.args[setSpec.args.length - 1], /opencode-go/);
  assert.match(settings.buildVerifyModelSettingSpec(target, { model: "deepseek-flash" }).args.at(-1), /deepseek-flash/);
});

test("get on an empty store returns empty settings", () => {
  const root = tempRepo();
  try {
    const target = { mode: "local", repoRoot: root, pythonBin: PYTHON_BIN };
    const result = run(settings.buildGetModelSettingsSpec(target));
    assert.equal(result.status, 0, result.stderr);
    const parsed = notebook.parseLastJsonLine(result.stdout, "get settings");
    assert.equal(parsed.ok, true);
    assert.equal(parsed.settings.mainModel, "");
    assert.equal(parsed.settings.memoryEnabled, false);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("set writes the side file atomically with mode 0600", () => {
  const root = tempRepo();
  try {
    const target = { mode: "local", repoRoot: root, pythonBin: PYTHON_BIN };
    const spec = settings.buildSetModelSettingsSpec(target, {
      mainModel: "opencode-go/deepseek-v4.1-flash",
      memoryModel: "opencode-go/deepseek-v4.1-flash",
      memoryProvider: "",
      verify: false,
    });
    const result = run(spec);
    assert.equal(result.status, 0, result.stderr);
    const parsed = notebook.parseLastJsonLine(result.stdout, "set settings");
    assert.equal(parsed.ok, true);
    assert.equal(parsed.verified, false);

    const file = sideFile(root);
    const data = JSON.parse(readFileSync(file, "utf8"));
    assert.equal(data.main_model, "opencode-go/deepseek-v4.1-flash");
    assert.equal(data.memory_model, "opencode-go/deepseek-v4.1-flash");
    // An unverified memory change must not inherit memory_enabled: true.
    assert.equal(data.memory_enabled, false);
    assert.equal(statSync(file).mode & 0o777, 0o600);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("a main-only save keeps the existing memory_enabled state", () => {
  const root = tempRepo();
  try {
    writeFileSync(
      sideFile(root),
      JSON.stringify({
        main_model: "opencode-go/deepseek-v4-pro",
        memory_model: "opencode-go/deepseek-v4.1-flash",
        memory_provider: "",
        memory_enabled: true,
      }),
    );
    const target = { mode: "local", repoRoot: root, pythonBin: PYTHON_BIN };
    const result = run(
      settings.buildSetModelSettingsSpec(target, {
        mainModel: "opencode-go/deepseek-v4.1-flash",
        verify: false,
      }),
    );
    assert.equal(result.status, 0, result.stderr);
    const data = JSON.parse(readFileSync(sideFile(root), "utf8"));
    assert.equal(data.main_model, "opencode-go/deepseek-v4.1-flash");
    assert.equal(data.memory_enabled, true);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("an invalid model string is refused and the file is not written", () => {
  const root = tempRepo();
  try {
    const target = { mode: "local", repoRoot: root, pythonBin: PYTHON_BIN };
    const spec = settings.buildSetModelSettingsSpec(target, {
      memoryModel: "bad model!",
      verify: false,
    });
    const result = run(spec);
    assert.equal(result.status, 0, result.stderr);
    const parsed = notebook.parseLastJsonLine(result.stdout, "invalid settings");
    assert.equal(parsed.ok, false);
    assert.match(parsed.message, /invalid memoryModel/);
    assert.equal(existsSync(sideFile(root)), false);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("a failed verify writes nothing and returns ok false", () => {
  const root = tempRepo();
  try {
    const before = JSON.stringify({
      main_model: "opencode-go/deepseek-v4.1-flash",
      memory_model: "opencode-go/deepseek-v4.1-flash",
      memory_provider: "",
      memory_enabled: true,
    });
    writeFileSync(sideFile(root), before);
    const result = runMode(
      root,
      "set",
      { memoryModel: "opencode/does-not-exist", verify: true },
      { MAGNOLIA_OPENCODE_V2_BIN: "/bin/false" },
    );
    assert.equal(result.status, 0, result.stderr);
    const parsed = notebook.parseLastJsonLine(result.stdout, "failed verify");
    assert.equal(parsed.ok, false);
    assert.equal(parsed.verified, false);
    assert.equal(readFileSync(sideFile(root), "utf8"), before);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("the probe sees a key stored in the Magnolia env file", () => {
  const root = tempRepo();
  const home = mkdtempSync(join(tmpdir(), "magnolia-home-"));
  try {
    const envFile = join(home, "env");
    writeFileSync(envFile, "DEEPSEEK_API_KEY=stored-in-file\n");
    const result = runMode(root, "keyenv", { key: "DEEPSEEK_API_KEY" }, {
      MAGNOLIA_ENV_FILE: envFile,
      DEEPSEEK_API_KEY: "",
    });
    assert.equal(result.status, 0, result.stderr);
    const parsed = notebook.parseLastJsonLine(result.stdout, "key env");
    assert.equal(parsed.ok, true);
  } finally {
    rmSync(root, { recursive: true, force: true });
    rmSync(home, { recursive: true, force: true });
  }
});
