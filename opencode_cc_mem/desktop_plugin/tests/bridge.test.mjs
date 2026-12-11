import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import Module, { createRequire } from "node:module";
import { dirname, resolve } from "node:path";
import test from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";
import vm from "node:vm";

import {
  buildFrontCommand,
  buildTargetCommand,
  formatCommandPreview,
  isLoopbackServerUrl,
  resolveEndpointMode,
  runCommandSpec,
} from "../dist/bridge.js";

const TESTS_DIR = dirname(fileURLToPath(import.meta.url));
const PLUGIN_ROOT = resolve(TESTS_DIR, "..");
const REPO_ROOT =
  process.env.MAGNOLIA_REPO_ROOT ||
  (existsSync(resolve(PLUGIN_ROOT, "..", "router_runner", "front.py"))
    ? resolve(PLUGIN_ROOT, "..", "..")
    : existsSync("/home/tjiang/repos/project_magnolia-front")
      ? "/home/tjiang/repos/project_magnolia-front"
      : resolve(PLUGIN_ROOT, "..", ".."));
const FRONT_CODE_ROOT = resolve(REPO_ROOT, "opencode_cc_mem");
const HAS_FRONT = existsSync(resolve(FRONT_CODE_ROOT, "router_runner", "front.py"));
const PYTHON_BIN =
  process.env.MAGNOLIA_PYTHON ||
  (existsSync(resolve(REPO_ROOT, ".venv", "bin", "python3"))
    ? resolve(REPO_ROOT, ".venv", "bin", "python3")
    : existsSync("/home/tjiang/repos/project_magnolia/.venv/bin/python3")
      ? "/home/tjiang/repos/project_magnolia/.venv/bin/python3"
      : "python3");

function createRendererHostStubs() {
  const events = [];
  const effects = [];
  const cleanups = [];
  const signals = [];
  const guiStub = {
    Plugin: { define: (def) => def },
    Ipc: { define: (def) => def },
    Command: Symbol("Command"),
    Panel: Symbol("Panel"),
    Slot: Symbol("Slot"),
  };
  const effectStub = {
    Schema: {
      Literals: (v) => v,
      Struct: (v) => v,
      Array: (v) => [v],
      NullOr: (v) => v,
      optional: (v) => v,
      String: "String",
      Boolean: "Boolean",
      Number: "Number",
    },
  };
  let trackingSet = null;
  let effectRuns = 0;
  const solidStub = {
    createSignal: (initial) => {
      let value = initial;
      const subscribers = new Set();
      const get = () => {
        if (trackingSet) trackingSet.add(subscribers);
        return value;
      };
      signals.push({ initial, get });
      return [
        get,
        (next) => {
          value = typeof next === "function" ? next(value) : next;
          for (const sub of [...subscribers]) {
            sub();
          }
          return value;
        },
      ];
    },
    createEffect: (fn) => {
      events.push("createEffect");
      const run = () => {
        effectRuns += 1;
        if (effectRuns > 50) {
          throw new Error("Infinite Solid createEffect loop detected");
        }
        const prev = trackingSet;
        const deps = new Set();
        trackingSet = deps;
        try {
          fn();
        } finally {
          trackingSet = prev;
        }
        for (const sub of deps) {
          sub.add(run);
        }
      };
      effects.push(run);
      run();
    },
    createMemo: (fn, _initial, opts) => {
      let cached = fn();
      return () => {
        const next = fn();
        if (opts && typeof opts.equals === "function" && opts.equals(cached, next)) {
          return cached;
        }
        cached = next;
        return cached;
      };
    },
    untrack: (fn) => {
      const prev = trackingSet;
      trackingSet = null;
      try {
        return fn();
      } finally {
        trackingSet = prev;
      }
    },
    onCleanup: (fn) => {
      cleanups.push(fn);
    },
    Show: (props) => {
      if (!props.when) {
        return typeof props.fallback === "function" ? props.fallback() : props.fallback;
      }
      return typeof props.children === "function"
        ? props.children(() => props.when)
        : props.children;
    },
    For: (props) =>
      (props.each || []).map((item, idx) => props.children(item, () => idx)),
  };
  const makeFakeEl = () => {
    const el = {
      style: {},
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
    };
    Object.defineProperty(el, "firstChild", { get: () => makeFakeEl() });
    Object.defineProperty(el, "nextSibling", { get: () => makeFakeEl() });
    return el;
  };
  const solidWebStub = {
    template: () => () => makeFakeEl(),
    insert: (_parent, accessor) =>
      typeof accessor === "function" ? accessor() : accessor,
    createComponent: (comp, props) => comp(props),
    memo: (fn) => fn,
    effect: (fn, init) => fn(init),
    style: (_el, next) => next,
    setAttribute: () => undefined,
    setStyleProperty: () => undefined,
    delegateEvents: () => undefined,
    addEventListener: () => undefined,
    use: (fn, el) => fn(el),
  };
  return {
    guiStub,
    effectStub,
    solidStub,
    solidWebStub,
    events,
    signals,
    rerunEffects: () => effects.forEach((fn) => fn()),
    runCleanups: () => cleanups.splice(0).forEach((fn) => fn()),
  };
}

function loadGuiBundleStrictSandboxedVm() {
  const guiBundlePath = resolve(PLUGIN_ROOT, "dist", "gui-experimental.cjs");
  assert.equal(existsSync(guiBundlePath), true);
  const code = readFileSync(guiBundlePath, "utf8");
  const stubs = createRendererHostStubs();
  const moduleObj = { exports: {} };
  const strictRequire = (request) => {
    if (request === "@opencode/plugin/gui") return stubs.guiStub;
    if (request === "effect") return stubs.effectStub;
    if (request === "solid-js") return stubs.solidStub;
    if (request === "solid-js/web") return stubs.solidWebStub;
    throw new Error(`Disallowed renderer require: ${request}`);
  };
  const sandbox = {
    module: moduleObj,
    exports: moduleObj.exports,
    require: strictRequire,
    btoa,
    URL,
    AbortController,
    AbortSignal,
    Set,
    Map,
    Error,
    TypeError,
    RegExp,
    Promise,
    console,
    setTimeout,
    clearTimeout,
  };
  // Evaluate without `Buffer` or `process` globals, matching sandboxed Electron renderers.
  vm.runInNewContext(code, sandbox, { filename: guiBundlePath });
  return { guiMod: moduleObj.exports, ...stubs };
}

function loadGuiBundleStrictRenderer() {
  const guiBundlePath = resolve(PLUGIN_ROOT, "dist", "gui-experimental.cjs");
  assert.equal(existsSync(guiBundlePath), true);
  assert.ok(readFileSync(guiBundlePath, "utf8").length > 0);

  const stubs = createRendererHostStubs();
  const require = createRequire(import.meta.url);
  const originalLoad = Module._load;

  // Strict renderer-only module whitelist matching @opencode/plugin/dist/gui/modules.js.
  // Any top-level `require("node:child_process")` or `electron` will throw immediately.
  Module._load = function strictRendererLoad(request, parent, isMain) {
    if (request === guiBundlePath) {
      return originalLoad.call(this, request, parent, isMain);
    }
    if (request === "@opencode/plugin/gui") return stubs.guiStub;
    if (request === "effect") return stubs.effectStub;
    if (request === "solid-js") return stubs.solidStub;
    if (request === "solid-js/web") return stubs.solidWebStub;
    throw new Error(`Disallowed top-level renderer require: ${request}`);
  };

  try {
    delete require.cache[guiBundlePath];
    const guiMod = require(guiBundlePath);
    return { guiMod, ...stubs };
  } finally {
    Module._load = originalLoad;
  }
}

test("resolveEndpointMode parses loopback URLs strictly and rejects lookalikes", () => {
  assert.equal(resolveEndpointMode("linux", true, "auto", ""), "local");
  assert.equal(
    resolveEndpointMode("linux", false, "auto", "https://remote.example:4096"),
    "ssh",
  );

  assert.equal(isLoopbackServerUrl("http://127.0.0.1:4096"), true);
  assert.equal(isLoopbackServerUrl("http://127.0.0.2:4096"), true);
  assert.equal(isLoopbackServerUrl("http://LOCALHOST:4096"), true);
  assert.equal(isLoopbackServerUrl("http://[::1]:4096"), true);

  assert.equal(isLoopbackServerUrl("https://localhost.evil.com:4096"), false);
  assert.equal(isLoopbackServerUrl("https://10.127.0.0.1:4096"), false);
  assert.equal(isLoopbackServerUrl("https://127.0.0.1.nip.io:4096"), false);
  assert.equal(isLoopbackServerUrl("not a url"), false);

  assert.equal(
    resolveEndpointMode("win32", false, "auto", "http://LOCALHOST:4096"),
    "wsl",
  );
  assert.equal(
    resolveEndpointMode("win32", false, "auto", "https://localhost.evil.com:4096"),
    "ssh",
  );
  assert.equal(
    resolveEndpointMode("win32", false, "auto", "https://127.0.0.1.nip.io:4096"),
    "ssh",
  );
  assert.equal(
    resolveEndpointMode("win32", false, "ssh", "http://127.0.0.1:4096"),
    "ssh",
  );
  assert.equal(
    resolveEndpointMode("linux", false, "local", "https://gpu.lab:4096"),
    "local",
  );
});

test("buildTargetCommand hardens wsl --exec, ssh --, quoting, and preview redaction", () => {
  const localSpec = buildFrontCommand(
    {
      mode: "local",
      repoRoot: "/srv/magnolia",
      pythonBin: "python3",
    },
    ["goal", "status", "--lane", "dev", "--goal-id", "g1"],
    { requirePty: false },
  );
  assert.equal(localSpec.command, "python3");
  assert.equal(localSpec.cwd, "/srv/magnolia/opencode_cc_mem");
  assert.equal(localSpec.usedPty, false);

  const wslSpec = buildFrontCommand(
    {
      mode: "wsl",
      repoRoot: "/srv/magnolia",
      pythonBin: "/srv/magnolia/.venv/bin/python3",
      wslDistro: " Ubuntu-22.04 ",
    },
    [
      "goal",
      "approve",
      "--lane",
      "dev",
      "--goal-id",
      "g1",
      "--round",
      "1",
      "--step",
      "make",
      "--nonce",
      "secret-nonce-123",
    ],
    { requirePty: true },
  );
  assert.equal(wslSpec.command, "wsl.exe");
  assert.equal(wslSpec.usedPty, true);
  assert.deepEqual(wslSpec.args.slice(0, 5), [
    "-d",
    "Ubuntu-22.04",
    "--cd",
    "/srv/magnolia/opencode_cc_mem",
    "--exec",
  ]);
  // Must pass single-line quote/newline-free `-c` bootstrap + ASCII base64.
  assert.equal(wslSpec.args[5], "/srv/magnolia/.venv/bin/python3");
  assert.equal(wslSpec.args[6], "-c");
  assert.doesNotMatch(wslSpec.args[7], /[\n\r'"]/);
  assert.match(wslSpec.args[8], /^[A-Za-z0-9+/=]+$/);

  const preview = formatCommandPreview(wslSpec);
  assert.doesNotMatch(preview, /secret-nonce-123/);
  assert.match(preview, /<pty-wrapper>/);

  const sshSpec = buildFrontCommand(
    {
      mode: "ssh",
      repoRoot: "/srv/magnolia",
      pythonBin: "python3",
      sshHost: " dev@gpu.example ",
    },
    ["goal", "approve", "--lane", "o'neil", "--nonce", "secret-ssh-nonce"],
    { requirePty: true },
  );
  assert.equal(sshSpec.command, "ssh");
  assert.equal(sshSpec.usedPty, true);
  assert.deepEqual(sshSpec.args.slice(0, 9), [
    "-T",
    "-o",
    "BatchMode=yes",
    "-o",
    "ConnectTimeout=10",
    "-o",
    "LogLevel=ERROR",
    "--",
    "dev@gpu.example",
  ]);
  assert.match(sshSpec.args[9], /^cd '\/srv\/magnolia\/opencode_cc_mem' && 'python3' '-c'/);
  const sshPreview = formatCommandPreview(sshSpec);
  assert.doesNotMatch(sshPreview, /secret-ssh-nonce/);
  assert.match(sshPreview, /<pty-wrapper>/);
  assert.match(sshPreview, /<redacted>/);

  // Empty non-executable CLI arguments (e.g. `--reason ""`) are allowed.
  const emptyReasonSpec = buildFrontCommand(
    { mode: "local", repoRoot: "/srv/magnolia", pythonBin: "python3" },
    ["goal", "reject", "--reason", ""],
  );
  assert.equal(emptyReasonSpec.args.at(-1), "");

  // Security validation: reject option injection, whitespace-only roots, NUL bytes, and empty argv.
  assert.throws(
    () =>
      buildTargetCommand(
        { mode: "local", repoRoot: "   ", pythonBin: "python3" },
        ["python3", "-V"],
      ),
    /repoRoot/,
  );
  assert.throws(
    () =>
      buildTargetCommand(
        { mode: "local", repoRoot: "/srv/magnolia", pythonBin: "   " },
        ["python3", "-V"],
      ),
    /pythonBin/,
  );
  assert.throws(
    () =>
      buildTargetCommand(
        {
          mode: "ssh",
          repoRoot: "/srv/magnolia",
          pythonBin: "python3",
          sshHost: "-oProxyCommand=id",
        },
        ["python3", "-V"],
      ),
    /must not start with '-'/,
  );
  assert.throws(
    () =>
      buildTargetCommand(
        { mode: "local", repoRoot: "/srv/magnolia\nfoo", pythonBin: "python3" },
        ["python3", "-V"],
      ),
    /newline/,
  );
  assert.throws(
    () =>
      buildTargetCommand(
        { mode: "local", repoRoot: "/srv/magnolia", pythonBin: "-python" },
        ["python3", "-V"],
      ),
    /must not start with '-'/,
  );
  assert.throws(
    () =>
      buildTargetCommand(
        {
          mode: "wsl",
          repoRoot: "/srv/magnolia",
          pythonBin: "python3",
          wslDistro: "--exec",
        },
        ["python3", "-V"],
      ),
    /must not start with '-'/,
  );
  assert.throws(
    () =>
      buildTargetCommand(
        { mode: "local", repoRoot: "/srv/magnolia", pythonBin: "python3" },
        [],
      ),
    /innerArgv/,
  );
  assert.throws(
    () =>
      buildTargetCommand(
        { mode: "local", repoRoot: "/srv/magnolia", pythonBin: "python3" },
        ["python3", "bad\0arg"],
      ),
    /NUL/,
  );
});

test("stdin-only PTY wrapper preserves clean stdout JSON, UTF-8, stderr separation, and cancellation", async () => {
  const target = {
    mode: "local",
    repoRoot: resolve(PLUGIN_ROOT, ".."),
    pythonBin: PYTHON_BIN,
  };

  // Non-PTY vs PTY isatty()
  const probePy = "import sys; raise SystemExit(0 if sys.stdin.isatty() else 3)";
  const nonPty = await runCommandSpec({
    ...buildTargetCommand(target, [PYTHON_BIN, "-c", probePy], { requirePty: false }),
    cwd: PLUGIN_ROOT,
  });
  assert.equal(nonPty.exitCode, 3);

  const withPty = await runCommandSpec({
    ...buildTargetCommand(target, [PYTHON_BIN, "-c", probePy], { requirePty: true }),
    cwd: PLUGIN_ROOT,
  });
  assert.equal(withPty.exitCode, 0);

  // Stdout JSON + multi-byte UTF-8 + separate stderr under PTY
  const jsonPy = [
    "import json, sys",
    "assert sys.stdin.isatty()",
    "print(json.dumps({'ok': False, 'note': 'éÅ→'}, ensure_ascii=False))",
    "print('stderr diagnostics', file=sys.stderr)",
    "raise SystemExit(3)",
  ].join("; ");
  const jsonRes = await runCommandSpec({
    ...buildTargetCommand(target, [PYTHON_BIN, "-c", jsonPy], { requirePty: true }),
    cwd: PLUGIN_ROOT,
  });
  assert.equal(jsonRes.exitCode, 3);
  assert.doesNotMatch(jsonRes.stdout, /\r\n/);
  assert.deepEqual(JSON.parse(jsonRes.stdout), { ok: false, note: "éÅ→" });
  assert.match(jsonRes.stderr, /stderr diagnostics/);

  // Timeout + AbortSignal kill
  const ac = new AbortController();
  const sleepCmd = {
    ...buildTargetCommand(target, [PYTHON_BIN, "-c", "import time; time.sleep(30)"], {
      requirePty: true,
    }),
    cwd: PLUGIN_ROOT,
  };
  setTimeout(() => ac.abort(), 80);
  const aborted = await runCommandSpec(sleepCmd, { signal: ac.signal, timeoutMs: 5000 });
  assert.equal(aborted.exitCode, 130);

  const timedOut = await runCommandSpec(sleepCmd, { timeoutMs: 120 });
  assert.equal(timedOut.exitCode, 124);

  // maxBufferBytes cap terminates cleanly with exit 137 without timer leaks
  const floodCmd = {
    ...buildTargetCommand(
      target,
      [PYTHON_BIN, "-c", "import sys; [sys.stdout.write('x'*512) for _ in range(32)]"],
      { requirePty: false },
    ),
    cwd: PLUGIN_ROOT,
  };
  const capped = await runCommandSpec(floodCmd, { maxBufferBytes: 256, timeoutMs: 5000 });
  assert.equal(capped.exitCode, 137);
  assert.ok(capped.stdout.length <= 256);
  assert.match(capped.stderr, /exceeded 256 bytes/);
});

test("front._require_terminal rejects non-PTY and preserves clean JSON under PTY", async (t) => {
  if (!HAS_FRONT) {
    const msg = `front.py not present under ${FRONT_CODE_ROOT}`;
    if (process.env.MAGNOLIA_REQUIRE_FRONT === "1") assert.fail(msg);
    t.skip(msg);
    return;
  }

  const target = {
    mode: "local",
    repoRoot: REPO_ROOT,
    pythonBin: PYTHON_BIN,
  };
  const frontArgs = [
    "approve",
    "--lane",
    "d0-nonexistent-lane",
    "--work-item",
    "wi-d0",
    "--nonce",
    "bad-nonce",
  ];

  const nonPty = await runCommandSpec({
    ...buildFrontCommand(target, frontArgs, { requirePty: false }),
    env: { PYTHONPATH: FRONT_CODE_ROOT },
  });
  assert.equal(nonPty.exitCode, 3);
  const nonPtyJson = JSON.parse(nonPty.stdout);
  assert.equal(nonPtyJson.code, 3);
  assert.match(nonPtyJson.error, /approval requires a terminal/);

  const withPty = await runCommandSpec({
    ...buildFrontCommand(target, frontArgs, { requirePty: true }),
    env: { PYTHONPATH: FRONT_CODE_ROOT },
  });
  assert.equal(withPty.usedPty, true);
  assert.equal(withPty.exitCode, 3);
  const withPtyJson = JSON.parse(withPty.stdout);
  assert.equal(withPtyJson.code, 3);
  assert.doesNotMatch(withPtyJson.error, /approval requires a terminal/);
  assert.match(withPtyJson.error, /lane|does not exist|not found/i);
});

test("server & strict renderer-only gui-experimental bundles + main/setup IPC behave safely", async () => {
  const serverMod = await import(
    pathToFileURL(resolve(PLUGIN_ROOT, "dist", "index.js")).href
  );
  assert.equal(serverMod.default.id, "magnolia.desktop");
  assert.equal(typeof serverMod.default.setup, "function");

  // 1) Zero-Buffer/Zero-process VM evaluation proves strict renderer sandbox compatibility.
  const vmLoaded = loadGuiBundleStrictSandboxedVm();
  assert.equal(typeof vmLoaded.guiMod.default.setup, "function");

  // 2) Full Node module-whitelist load + main/setup integration verification.
  const { guiMod, events, signals, rerunEffects, runCleanups } =
    loadGuiBundleStrictRenderer();
  assert.equal(typeof guiMod.default, "object");
  assert.equal(typeof guiMod.default.main, "function");
  assert.equal(typeof guiMod.default.setup, "function");

  let providedImpl;
  const ac = new AbortController();
  const makeMainCtx = (options, endpoints = new Map()) => ({
    options,
    signal: ac.signal,
    serverEndpoints: { get: (id) => endpoints.get(id) },
    provide(_token, impl) {
      providedImpl = impl;
      return { dispose() {} };
    },
  });

  // Missing repoRoot returns clean structured error instead of falling back to personal path.
  await guiMod.default.main(makeMainCtx({}));
  const missingRootProbe = await providedImpl.probeEnvironment(
    {},
    { window: 1, signal: ac.signal },
  );
  assert.equal(missingRootProbe.ok, false);
  assert.match(missingRootProbe.message, /options\.repoRoot/);

  // Unknown non-sidecar serverId fails explicitly instead of guessing local.
  const unknownServerProbe = await providedImpl.probeEnvironment(
    { serverId: "missing-server" },
    { window: 1, signal: ac.signal },
  );
  assert.equal(unknownServerProbe.ok, false);
  assert.match(unknownServerProbe.message, /Unknown server endpoint/);

  // Real repoRoot + pythonBin executes probeEnvironment + runPtyGateSelfTest over IPC.
  await guiMod.default.main(
    makeMainCtx({ repoRoot: REPO_ROOT, pythonBin: PYTHON_BIN }),
  );
  assert.equal("runFrontCommand" in providedImpl, false);
  const okProbe = await providedImpl.probeEnvironment(
    {},
    { window: 1, signal: ac.signal },
  );
  assert.equal(okProbe.ok, true);
  assert.equal(okProbe.frontAvailable, HAS_FRONT);
  assert.equal(okProbe.mode, "local");

  const gateRes = await providedImpl.runPtyGateSelfTest(
    {},
    { window: 1, signal: ac.signal },
  );
  assert.equal(gateRes.ok, true);
  assert.equal(gateRes.nonTtyBlocked, true);
  assert.equal(gateRes.ptyAllowed, true);

  const healthRes = await providedImpl.probeHealth(
    { sessionDirectory: `${REPO_ROOT}/opencode_cc_mem/projects/front` },
    { window: 1, signal: ac.signal },
  );
  assert.equal(healthRes.mode, "local");
  assert.equal(healthRes.workspaceMode, "front");
  assert.equal(healthRes.workspaceLabel, "Front Desk");
  // `na` is valid when the active serve config does not list the server.
  assert.ok(["up", "down", "disabled", "na"].includes(healthRes.tools.state));
  assert.ok(["up", "down", "disabled", "na"].includes(healthRes.memory.state));
  assert.ok(["up", "down", "disabled", "na"].includes(healthRes.perspicacite.state));
  assert.ok(["up", "down", "na"].includes(healthRes.cluster.state));

  const molAsset = await providedImpl.loadViewerAsset(
    { asset: "3dmol" },
    { window: 1, signal: ac.signal },
  );
  assert.equal(molAsset.ok, true);
  assert.ok(molAsset.script.length > 500_000);

  // Even when evaluated without CJS __dirname (Windows Electron sidecar host), loadViewerAsset must still resolve 3Dmol.
  let vmProvidedImpl;
  await vmLoaded.guiMod.default.main({
    options: { repoRoot: REPO_ROOT, pythonBin: PYTHON_BIN },
    signal: ac.signal,
    serverEndpoints: { get: () => undefined },
    provide(_token, impl) {
      vmProvidedImpl = impl;
      return { dispose() {} };
    },
  });
  const vmMolAsset = await vmProvidedImpl.loadViewerAsset(
    { asset: "3dmol" },
    { window: 1, signal: ac.signal },
  );
  assert.equal(vmMolAsset.ok, true);
  assert.ok(vmMolAsset.script.length > 500_000);

  const badArtifactRead = await providedImpl.readArtifact(
    { lane: "front", relPath: "../../etc/passwd" },
    { window: 1, signal: ac.signal },
  );
  assert.equal(badArtifactRead.ok, false);
  assert.match(badArtifactRead.message, /\.\.|traversal|relative/i);

  const colStatus = await providedImpl.getCollegiumStatus(
    {},
    { window: 1, signal: ac.signal },
  );
  assert.equal(colStatus.ok, true);
  assert.equal("token" in colStatus, false);
  assert.equal("shareCollegiumDraft" in providedImpl, false);
  assert.equal("previewCollegiumDraft" in providedImpl, true);
  const badPreview = await providedImpl.previewCollegiumDraft(
    { draftId: "--help" },
    { window: 1, signal: ac.signal },
  );
  assert.equal(badPreview.ok, false);

  // Verify setup() registers Command (with enabled), 2 Slots (session.header + window.bottom), and Panel cleanly.
  const abortedSignals = [];
  const healthResolvers = [];
  const healthAborted = [];
  const watchResolvers = [];
  const watchAborted = [];
  const watchInputs = [];
  const fakeBridge = {
    probeEnvironment(_input, opts) {
      opts?.signal?.addEventListener("abort", () => abortedSignals.push(true), {
        once: true,
      });
      return new Promise(() => {});
    },
    runPtyGateSelfTest: providedImpl.runPtyGateSelfTest,
    probeHealth(_input, opts) {
      opts?.signal?.addEventListener("abort", () => healthAborted.push(true), {
        once: true,
      });
      return new Promise((resolveHealth) => {
        healthResolvers.push(resolveHealth);
      });
    },
    pollWatch(_input, opts) {
      watchInputs.push(_input);
      opts?.signal?.addEventListener("abort", () => watchAborted.push(true), {
        once: true,
      });
      return new Promise((resolveWatch) => {
        watchResolvers.push(resolveWatch);
      });
    },
    approveGoalStep: providedImpl.approveGoalStep,
    rejectGoalStep: providedImpl.rejectGoalStep,
    controlGoal: providedImpl.controlGoal,
    approveWorkItem: providedImpl.approveWorkItem,
    controlWorkItem: providedImpl.controlWorkItem,
  };
  let activeSession = null;
  const added = [];
  const capturedButtons = [];
  const capturedIconButtons = [];
  const serverRefs = new Map([
    ["sidecar", { id: "sidecar", name: "Local", builtin: true, connected: true, compatible: true }],
    ["http://127.0.0.1:4096", { id: "http://127.0.0.1:4096", name: "WSL", builtin: false, connected: false, compatible: true }],
  ]);
  const runCommands = [];
  const toasts = [];
  guiMod.default.setup({
    id: "magnolia.desktop",
    options: { repoRoot: REPO_ROOT },
    signal: ac.signal,
    t: (k) => k,
    ui: {
      Button: (props) => {
        capturedButtons.push(props);
        return null;
      },
      IconButton: (props) => {
        capturedIconButtons.push(props);
        return null;
      },
      Tooltip: (props) => props.children,
    },
    servers: {
      list: () => [...serverRefs.keys()],
      get: (id) => serverRefs.get(id),
    },
    sessions: { current: () => activeSession },
    screen: { current: () => undefined },
    commands: {
      run: (id) => {
        runCommands.push(id);
        return true;
      },
    },
    keybinds: { keybind: () => ["Ctrl", "T"] },
    toast: { show: (t) => toasts.push(t) },
    layout: { open() {}, toggle() {} },
    main: () => fakeBridge,
    add(kind, entry) {
      added.push([kind, entry]);
      return { dispose() {} };
    },
  });
  assert.equal(added.length, 4);
  const cmd = added[0][1]();
  assert.equal(cmd.id, "open-watch");
  assert.equal(cmd.enabled, false);
  assert.equal(added[1][1].at, "session.header");
  assert.equal(added[2][1].at, "window.bottom");

  // Render session.header (both compact=false and compact=true) and window.bottom cleanly.
  added[1][1].render({
    session: {
      server: { id: "sidecar", name: "Local", connected: true, compatible: true },
      directory: `${REPO_ROOT}/opencode_cc_mem/projects/front`,
    },
    screen: {},
    active: true,
    compact: false,
  });
  added[1][1].render({
    session: {
      server: { id: "sidecar", name: "Local", connected: true, compatible: true },
      directory: `${REPO_ROOT}/opencode_cc_mem/projects/xiulian`,
    },
    screen: {},
    active: true,
    compact: true,
  });
  added[2][1].render({});
  assert.ok(capturedIconButtons.length >= 2);
  const terminalIcon = capturedIconButtons.find((b) => b.icon === "terminal");
  assert.ok(terminalIcon);
  terminalIcon.onClick();
  assert.deepEqual(runCommands, ["terminal.toggle"]);

  // Overlapping refreshHealth: forced second call aborts first and newer response wins.
  activeSession = {
    server: { id: "http://127.0.0.1:4096", name: "WSL", connected: true, compatible: true },
    directory: `${REPO_ROOT}/opencode_cc_mem/projects/front`,
  };
  rerunEffects();
  assert.equal(healthResolvers.length, 1);
  const refreshIcon = capturedIconButtons[capturedIconButtons.length - 1];
  const refreshPromise = refreshIcon.onClick();
  assert.equal(healthAborted.length, 1);
  assert.equal(healthResolvers.length, 2);

  const healthSig = signals.find((s) => s.initial === null);
  const refreshingSig = signals.find((s) => s.initial === false);
  assert.ok(healthSig && refreshingSig);
  assert.equal(refreshingSig.get(), true);

  healthResolvers[1]({
    ok: true,
    checkedAt: "2026-12-06T18:00:00Z",
    mode: "local",
    workspaceMode: "front",
    workspaceLabel: "Front Desk",
    tools: { state: "up", label: "Tools", detail: "newer" },
    memory: { state: "up", label: "Memory", detail: "newer" },
    perspicacite: { state: "up", label: "Perspicacite", detail: "newer" },
    cluster: { state: "na", label: "Cluster", detail: "newer" },
    detail: "newer",
  });
  await refreshPromise;
  assert.equal(healthSig.get()?.tools.detail, "newer");
  assert.equal(refreshingSig.get(), false);

  // Stale first health probe resolves late and must not overwrite newer result.
  healthResolvers[0]({
    ok: false,
    checkedAt: "2026-12-06T17:59:00Z",
    mode: "local",
    workspaceMode: "front",
    workspaceLabel: "Front Desk",
    tools: { state: "down", label: "Tools", detail: "stale" },
    memory: { state: "down", label: "Memory", detail: "stale" },
    perspicacite: { state: "down", label: "Perspicacite", detail: "stale" },
    cluster: { state: "na", label: "Cluster", detail: "stale" },
    detail: "stale",
  });
  await Promise.resolve();
  assert.equal(healthSig.get()?.tools.detail, "newer");

  const serverObj = { id: "server-a", name: "Server A", connected: true, compatible: true };
  const panelSession = {
    key: "server-a\nses-front",
    server: serverObj,
    directory: `${REPO_ROOT}/opencode_cc_mem/projects/front`,
  };
  const panel = added[3][1];
  const beforePanelSigLen = signals.length;
  const view = panel.render({
    session: panelSession,
    tab: {},
    screen: {},
  });
  assert.equal(events.includes("createEffect"), true);
  const panelSignals = signals.slice(beforePanelSigLen);
  const snapshotSig = panelSignals.find((s) => s.initial === null);
  const pollingSig = panelSignals.find((s) => s.initial === false);
  assert.ok(snapshotSig && pollingSig);
  assert.equal(watchResolvers.length, 1);
  // The first poll uses the session's project, not a server-picked "best" lane.
  assert.equal(watchInputs.at(-1)?.lane, "front");

  // B4: forced Watch refresh aborts prior poll and keeps pollingWatch true until newest finishes.
  const refreshWatchBtn = capturedButtons.find((b) => b["aria-label"] === "Refresh Watch now");
  assert.ok(refreshWatchBtn);
  const forcedPromise = refreshWatchBtn.onClick();
  assert.equal(watchAborted.length, 1);
  assert.equal(watchResolvers.length, 2);
  assert.equal(pollingSig.get(), true);
  watchResolvers[0]({
    ok: true,
    checkedAt: "2026-12-06T19:59:00Z",
    mode: "local",
    frontAvailable: true,
    message: "stale forced poll",
    selectedLane: "goal-pilot",
    lanes: [],
    goals: [],
    activeGoal: null,
    goalError: "",
    jobs: [],
    totalJobs: 0,
    pendingCount: 0,
  });
  await Promise.resolve();
  // Newer forced poll still in flight -> pollingSig remains true and stale snapshot ignored.
  assert.equal(pollingSig.get(), true);
  assert.equal(snapshotSig.get(), null);

  watchResolvers[1]({
    ok: true,
    checkedAt: "2026-12-06T20:00:00Z",
    mode: "local",
    frontAvailable: true,
    message: "fresh forced poll",
    selectedLane: "goal-pilot",
    lanes: [],
    goals: [],
    activeGoal: null,
    goalError: "",
    jobs: [],
    totalJobs: 0,
    pendingCount: 0,
  });
  await forcedPromise;
  assert.equal(pollingSig.get(), false);
  assert.equal(snapshotSig.get()?.message, "fresh forced poll");

  // Server switch aborts any subsequent poll and discards stale snapshot.
  const forcedPromise2 = refreshWatchBtn.onClick();
  assert.equal(watchResolvers.length, 3);
  serverObj.id = "server-b";
  rerunEffects();
  assert.equal(watchAborted.length >= 2, true);

  watchResolvers[2]({
    ok: true,
    checkedAt: "2026-12-06T20:01:00Z",
    mode: "local",
    frontAvailable: true,
    message: "stale server-a watch result",
    selectedLane: "goal-pilot",
    lanes: [],
    goals: [],
    activeGoal: null,
    goalError: "",
    jobs: [],
    totalJobs: 0,
    pendingCount: 0,
  });
  await forcedPromise2;
  // Panel remains clean after server switch (stale server-a response discarded).
  assert.equal(snapshotSig.get(), null);

  // Same-server tab switch: the panel follows the new session's project.
  const pollsBeforeTabSwitch = watchInputs.length;
  panelSession.key = "server-a\nses-xiulian";
  panelSession.directory = `${REPO_ROOT}/opencode_cc_mem/projects/xiulian`;
  rerunEffects();
  assert.equal(watchInputs.length, pollsBeforeTabSwitch + 1);
  assert.equal(watchInputs.at(-1)?.lane, "xiulian");

  ac.abort();
  runCleanups();
  void view;
});
