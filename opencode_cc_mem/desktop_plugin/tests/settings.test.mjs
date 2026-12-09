import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, statSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import test from "node:test";
import { pathToFileURL, fileURLToPath } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const PLUGIN_ROOT = resolve(__dirname, "..");
const PYTHON_BIN = existsSync("/home/tjiang/repos/project_magnolia/.venv/bin/python3")
  ? "/home/tjiang/repos/project_magnolia/.venv/bin/python3"
  : "python3";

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

function run(spec) {
  return spawnSync(spec.command, spec.args, {
    input: spec.stdinText,
    encoding: "utf8",
    env: process.env,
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

    const file = join(root, "opencode_cc_mem", ".magnolia", "llm-setup.json");
    const data = JSON.parse(readFileSync(file, "utf8"));
    assert.equal(data.main_model, "opencode-go/deepseek-v4.1-flash");
    assert.equal(data.memory_model, "opencode-go/deepseek-v4.1-flash");
    assert.equal("memory_enabled" in data, false);
    assert.equal(statSync(file).mode & 0o777, 0o600);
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
    assert.equal(existsSync(join(root, "opencode_cc_mem", ".magnolia", "llm-setup.json")), false);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});
