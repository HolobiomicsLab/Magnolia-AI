import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import {
  cpSync,
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  writeFileSync,
} from "node:fs";
import Module, { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import {
  formatCommandPreview,
  runCommandSpec,
} from "../dist/bridge.js";
import {
  assertIdentifier,
  assertInboxAckId,
  assertNonce,
  assertRound,
  buildApproveGoalSpec,
  buildApproveWorkItemSpec,
  buildControlGoalSpec,
  buildControlWorkItemSpec,
  buildRejectGoalSpec,
  buildWatchPollSpec,
  normalizeReason,
  parseFrontInboxAckStdout,
  parseWatchActionResult,
  parseWatchPollStdout,
  resolveSessionScope,
  WATCH_POLL_PY,
} from "../dist/watch.js";

const TESTS_DIR = dirname(fileURLToPath(import.meta.url));
const PLUGIN_ROOT = resolve(TESTS_DIR, "..");
const REPO_ROOT =
  process.env.MAGNOLIA_REPO_ROOT ||
  (existsSync(resolve(PLUGIN_ROOT, "..", "router_runner", "front.py"))
    ? resolve(PLUGIN_ROOT, "..", "..")
    : "/home/tjiang/repos/project_magnolia-front");
const HAS_FRONT = existsSync(resolve(REPO_ROOT, "opencode_cc_mem", "router_runner", "front.py"));
const PYTHON_BIN =
  process.env.MAGNOLIA_PYTHON ||
  (existsSync(resolve(REPO_ROOT, ".venv", "bin", "python3"))
    ? resolve(REPO_ROOT, ".venv", "bin", "python3")
    : existsSync("/home/tjiang/repos/project_magnolia/.venv/bin/python3")
      ? "/home/tjiang/repos/project_magnolia/.venv/bin/python3"
      : "python3");

function loadMainExport() {
  const guiBundlePath = resolve(PLUGIN_ROOT, "dist", "gui-experimental.cjs");
  const stub = {
    guiStub: {
      Plugin: { define: (d) => d },
      Ipc: { define: (d) => d },
      Command: Symbol("Command"),
      Panel: Symbol("Panel"),
      Slot: Symbol("Slot"),
    },
    effectStub: {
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
    },
    solidStub: {
      createSignal: (v) => [() => v, () => v],
      createEffect: () => {},
      createMemo: (fn) => () => fn(),
      untrack: (fn) => fn(),
      onCleanup: () => {},
      Show: () => null,
      For: () => null,
    },
    solidWebStub: {
      template: () => () => ({
        style: {},
        addEventListener: () => {},
        removeEventListener: () => {},
      }),
      insert: () => {},
      createComponent: () => null,
      memo: (f) => f,
      effect: () => {},
      style: () => {},
      setAttribute: () => {},
      setStyleProperty: () => {},
      delegateEvents: () => {},
      addEventListener: () => {},
      use: (fn, el) => fn(el),
    },
  };
  const require = createRequire(import.meta.url);
  const origLoad = Module._load;
  Module._load = function (request, parent, isMain) {
    if (request === guiBundlePath) return origLoad.call(this, request, parent, isMain);
    if (request === "@opencode/plugin/gui") return stub.guiStub;
    if (request === "effect") return stub.effectStub;
    if (request === "solid-js") return stub.solidStub;
    if (request === "solid-js/web") return stub.solidWebStub;
    throw new Error(`Disallowed require: ${request}`);
  };
  try {
    delete require.cache[guiBundlePath];
    return require(guiBundlePath).default;
  } finally {
    Module._load = origLoad;
  }
}

test("WATCH_POLL_PY stays strictly ASCII so btoa() never throws", () => {
  for (let i = 0; i < WATCH_POLL_PY.length; i += 1) {
    const code = WATCH_POLL_PY.charCodeAt(i);
    assert.ok(code <= 0x7f, `Non-ASCII char code ${code} at offset ${i}`);
  }
});

test("D2 command builders validate inputs, enforce requirePty for approvals, and handle leading dashes in --reason", () => {
  const wslTarget = {
    mode: "wsl",
    repoRoot: "/srv/mag",
    pythonBin: "/srv/mag/.venv/bin/python3",
    wslDistro: "Ubuntu",
  };

  assert.throws(() => assertIdentifier("../etc", "lane"), /Invalid lane/);
  assert.throws(() => assertIdentifier("-rf", "goalId"), /Invalid goalId/);
  assert.throws(() => assertNonce("short"), /Invalid nonce/);
  assert.throws(() => assertNonce("-n"), /Invalid nonce/);
  assert.throws(() => assertRound(-1), /Invalid round/);
  assert.throws(() => assertRound(1.5), /Invalid round/);

  assert.equal(normalizeReason("line1\nline2\0\r"), "line1 line2");

  const approveGoalSpec = buildApproveGoalSpec(wslTarget, {
    lane: "goal-pilot",
    goalId: "pilot-1",
    round: 2,
    step: "apply",
    nonce: "abcdef1234567890",
  });
  assert.equal(approveGoalSpec.usedPty, true);
  assert.equal(approveGoalSpec.command, "wsl.exe");
  assert.ok(approveGoalSpec.args.includes("goal"));
  assert.ok(approveGoalSpec.args.includes("approve"));
  assert.equal(approveGoalSpec.args.includes("abcdef1234567890"), true);
  assert.doesNotMatch(formatCommandPreview(approveGoalSpec), /abcdef1234567890/);
  assert.match(
    formatCommandPreview({
      command: "python3",
      args: ["-m", "router_runner.front", "change", "approve", "--nonce", "abcdef1234567890"],
      usedPty: true,
    }),
    /--nonce <redacted>/,
  );

  const approveWorkSpec = buildApproveWorkItemSpec(wslTarget, {
    lane: "goal-pilot",
    kind: "change",
    workItemId: "wi_123456",
    nonce: "nonce_value_1234",
  });
  assert.equal(approveWorkSpec.usedPty, true);
  assert.deepEqual(
    approveWorkSpec.args.slice(-9),
    [
      "router_runner.front",
      "change",
      "approve",
      "--lane",
      "goal-pilot",
      "--work-item",
      "wi_123456",
      "--nonce",
      "nonce_value_1234",
    ],
  );
  assert.doesNotMatch(formatCommandPreview(approveWorkSpec), /nonce_value_1234/);

  // B3: leading '--' in reason must use `--reason=...` so Python argparse does not misparse it.
  const rejectSpec = buildRejectGoalSpec(wslTarget, {
    lane: "goal-pilot",
    goalId: "pilot-1",
    round: 2,
    step: "apply",
    reason: "--help\nretry",
  });
  assert.equal(rejectSpec.usedPty, false);
  assert.ok(rejectSpec.args.includes("--reason=--help retry"));

  const stopGoalSpec = buildControlGoalSpec(wslTarget, {
    lane: "goal-pilot",
    goalId: "pilot-1",
    action: "stop",
  });
  assert.equal(stopGoalSpec.usedPty, false);
  assert.deepEqual(stopGoalSpec.args.slice(-6), [
    "goal",
    "stop",
    "--lane",
    "goal-pilot",
    "--goal-id",
    "pilot-1",
  ]);

  const fetchJobSpec = buildControlWorkItemSpec(wslTarget, {
    lane: "goal-pilot",
    workItemId: "wi_123456",
    action: "fetch",
  });
  assert.equal(fetchJobSpec.usedPty, false);
  assert.deepEqual(fetchJobSpec.args.slice(-6), [
    "change",
    "status",
    "--lane",
    "goal-pilot",
    "--work-item",
    "wi_123456",
  ]);

  const parsedErr = parseWatchActionResult(
    {
      exitCode: 3,
      stdout: '{"error":"STOP exists; cannot approve","code":3}\n',
      stderr: "STOP exists; cannot approve\n",
      usedPty: true,
      commandPreview: "preview",
    },
    "goal.approve",
  );
  assert.equal(parsedErr.ok, false);
  assert.equal(parsedErr.message, "STOP exists; cannot approve");

  const pollSpec = buildWatchPollSpec(wslTarget, { lane: "goal-pilot" });
  const totalArgChars = [pollSpec.command, ...pollSpec.args].join(" ").length;
  assert.ok(totalArgChars < 512, `Expected compact wsl.exe argv (<512 chars), got ${totalArgChars}`);
  assert.equal(pollSpec.stdinText, WATCH_POLL_PY);
  assert.equal(pollSpec.usedPty, false);
});

test("D2 pollWatch handles missing front.py gracefully and reads available goal stores without mutation", async () => {
  // Check repoRoot without router_runner.front returns frontAvailable: false cleanly.
  const expRoot = resolve(PLUGIN_ROOT, "..", "..");
  if (!existsSync(resolve(expRoot, "opencode_cc_mem", "router_runner", "front.py"))) {
    const specMissing = buildWatchPollSpec(
      { mode: "local", repoRoot: expRoot, pythonBin: PYTHON_BIN },
      {},
    );
    const resMissing = await runCommandSpec(specMissing);
    assert.equal(resMissing.exitCode, 0, resMissing.stderr);
    const parsedMissing = parseWatchPollStdout(resMissing.stdout, "local");
    assert.equal(parsedMissing.frontAvailable, false);
  }

  // Optional check against local historical pilot fixtures when present on developer machine.
  const runFixtureDir = join(
    REPO_ROOT,
    "opencode_cc_mem",
    "projects",
    "goal-pilot",
    ".magnolia",
    "goals",
    "pilot-run-1796244821",
  );
  if (!HAS_FRONT || !existsSync(runFixtureDir)) {
    return;
  }

  const guiMod = loadMainExport();
  let providedImpl;
  const ac = new AbortController();
  await guiMod.main({
    options: { repoRoot: REPO_ROOT, pythonBin: PYTHON_BIN },
    signal: ac.signal,
    serverEndpoints: { get: () => undefined },
    provide(_t, impl) {
      providedImpl = impl;
      return { dispose() {} };
    },
  });

  const runSnap = await providedImpl.pollWatch(
    { lane: "goal-pilot", goalId: "pilot-run-1796244821", statusFilter: "all" },
    { window: 1, signal: ac.signal },
  );
  assert.equal(runSnap.ok, true);
  assert.equal(runSnap.frontAvailable, true);
  assert.equal(runSnap.selectedLane, "goal-pilot");
  assert.equal(runSnap.activeGoal?.goalId, "pilot-run-1796244821");
  assert.equal(runSnap.activeGoal?.phase, "completed");
  assert.ok(runSnap.activeGoal?.rounds.length >= 1);
  // Goal-owned completed jobs carry goalId cleanly.
  const applyJob = runSnap.jobs.find((j) => j.workItemId === "wi_9d49c4c93ab9");
  assert.ok(applyJob);
  assert.equal(applyJob.goalId, "pilot-run-1796244821");
  assert.match(applyJob.patchPreview, /src\/textstats\.py|textstats/);
});

test("D2 fixes B1-B3, S2 and enforces Safety Property G1 across goal + change approvals, reject(--help), stop/resume/fetch", async (t) => {
  if (!HAS_FRONT) {
    const msg = `front.py not present under ${REPO_ROOT}/opencode_cc_mem`;
    if (process.env.MAGNOLIA_REQUIRE_FRONT === "1") assert.fail(msg);
    t.skip(msg);
    return;
  }

  const scratch = mkdtempSync(join(tmpdir(), "magnolia-d2-g1-"));
  try {
    const codeRoot = join(scratch, "opencode_cc_mem");
    mkdirSync(codeRoot, { recursive: true });
    cpSync(join(REPO_ROOT, "opencode_cc_mem", "router_runner"), join(codeRoot, "router_runner"), {
      recursive: true,
      filter: (src) => !src.includes("__pycache__"),
    });
    cpSync(join(REPO_ROOT, "opencode_cc_mem", "campaign_runner"), join(codeRoot, "campaign_runner"), {
      recursive: true,
      filter: (src) => !src.includes("__pycache__"),
    });

    const laneDir = join(codeRoot, "projects", "test-lane");
    mkdirSync(join(laneDir, "src"), { recursive: true });
    mkdirSync(join(laneDir, "tests"), { recursive: true });
    writeFileSync(join(laneDir, "agent.json"), JSON.stringify({ enabled: true, always_on: { enabled: false } }), "utf8");
    writeFileSync(join(laneDir, "src", "app.py"), "x = 1\n", "utf8");
    writeFileSync(join(laneDir, "src", "extra.py"), "y = 2\n", "utf8");
    writeFileSync(join(laneDir, "tests", "test_app.py"), "print(0)\n", "utf8");

    const reqStandalone = join(scratch, "req-standalone.json");
    writeFileSync(
      reqStandalone,
      JSON.stringify({
        title: "Standalone change",
        request: "Verify app.py stays valid.",
        targets: ["src/app.py"],
        read_only: [],
        verify: [PYTHON_BIN, "-m", "py_compile", "src/app.py"],
        budget: { max_tokens: 10000, max_wall_minutes: 5, max_cost_usd: 0.1 },
      }),
      "utf8",
    );

    const reqGoal = join(scratch, "req-goal.json");
    writeFileSync(
      reqGoal,
      JSON.stringify({
        title: "Goal round 0 fix",
        request: "Update x = 2 in src/app.py cleanly.",
        targets: ["src/app.py"],
        read_only: ["tests/test_app.py"],
        verify: [PYTHON_BIN, "-m", "py_compile", "src/app.py"],
        budget: { max_tokens: 10000, max_wall_minutes: 5, max_cost_usd: 0.1 },
      }),
      "utf8",
    );

    // Bootstrap:
    // - 1 standalone agentd work item (pending)
    // - goal-make-1 in waiting_make_approval with REAL agentd work item + rounds/0/proposal.json (tests B1, B2, approveGoalStep ok, rejectGoalStep --help)
    // - goal-apply-1 in waiting_apply_approval with change.patch preview + goal stop/resume
    // - goal-corrupt with broken state.json (tests S2)
    const bootstrapPy = `
import json, pathlib
from router_runner import front
from router_runner.goal_driver import GoalStore, initial_state

standalone = front.change_submit("test-lane", ${JSON.stringify(reqStandalone)})
goal_make_sub = front.change_submit("test-lane", ${JSON.stringify(reqGoal)})
proj = pathlib.Path(${JSON.stringify(laneDir)})

base_goal = {
    "schema": 1,
    "goal": "Improve app.py safely",
    "allowed": {"targets": ["src/app.py", "src/extra.py"], "read_only": ["tests/**"], "forbid": [".magnolia/**", "GOAL.md", "agent.json", "tests/**"]},
    "goal_test": {"argv": [${JSON.stringify(PYTHON_BIN)}, "tests/test_app.py"], "score_argv": [${JSON.stringify(PYTHON_BIN)}, "tests/test_app.py"], "timeout_seconds": 30, "metric": {"name": "errors", "direction": "min", "target": 0}},
    "goal_test_files": ["tests/test_app.py"],
    "budget": {"max_rounds": 4, "max_tokens": 50000, "max_cost_usd": 1.0, "max_wall_minutes": 30, "max_jobs": 10},
    "proposer": {"model": "m", "agent": "project-reader"},
    "evaluator": {"model": "m", "agent": "project-reader"},
    "approval": "per_round",
    "kill": {"no_progress_rounds": 3, "repeated_failures": 2, "goal_test_failures": 2}
}

# 1) goal-make-1 (real agentd work item + proposal.json -> tests B1 dedup, B2 proposal.json, approveGoalStep success, rejectGoalStep --help)
s1 = GoalStore(proj, "goal-make-1")
s1.root.mkdir(parents=True, exist_ok=True)
s1.rounds.mkdir(parents=True, exist_ok=True)
s1.goal_path.write_text(json.dumps(base_goal), encoding="utf-8")
st1 = initial_state()
st1["phase"] = "waiting_make_approval"
st1["round"] = 0
st1["pending_approval"] = {
    "round": 0,
    "step": "make",
    "work_item": goal_make_sub["work_item"],
    "nonce": goal_make_sub["nonce"],
    "content_hash": goal_make_sub["content_hash"],
}
s1.save_state(st1)
(s1.root / "decisions.jsonl").touch()
(s1.root / "kill-ledger.jsonl").touch()
r0 = s1.round_dir(0)
r0.mkdir(parents=True, exist_ok=True)
(r0 / "make-approval.json").write_text(json.dumps({"work_item": goal_make_sub["work_item"], "nonce": goal_make_sub["nonce"], "content_hash": goal_make_sub["content_hash"]}), encoding="utf-8")
(r0 / "proposal.json").write_text(json.dumps({"kind": "bounded_change", "request": json.loads(pathlib.Path(${JSON.stringify(reqGoal)}).read_text())}), encoding="utf-8")

# 2) goal-apply-1 (waiting_apply_approval + patch preview + stop test)
s2 = GoalStore(proj, "goal-apply-1")
s2.root.mkdir(parents=True, exist_ok=True)
s2.rounds.mkdir(parents=True, exist_ok=True)
s2.goal_path.write_text(json.dumps(base_goal), encoding="utf-8")
st2 = initial_state()
st2["phase"] = "waiting_apply_approval"
st2["round"] = 0
st2["pending_approval"] = {
    "round": 0,
    "step": "apply",
    "work_item": "wi_fake_apply",
    "nonce": "goal_nonce_12345678",
    "content_hash": "hash_goal_1234",
}
s2.save_state(st2)
(s2.root / "decisions.jsonl").touch()
(s2.root / "kill-ledger.jsonl").touch()
(s2.root / "driver.log").write_text("driver boot ok\\nwaiting_apply_approval\\n", encoding="utf-8")
r0_2 = s2.round_dir(0)
r0_2.mkdir(parents=True, exist_ok=True)
(r0_2 / "make-approval.json").write_text(json.dumps({"work_item": "wi_fake_make_for_apply", "nonce": "n_fake_make_1234", "content_hash": "h_fake"}), encoding="utf-8")
run_dir = proj / "runs" / "2026-12-06_bounded-change_wi_fake_make_for_apply"
(run_dir / "reports").mkdir(parents=True, exist_ok=True)
(run_dir / "work").mkdir(parents=True, exist_ok=True)
(run_dir / "work" / "change.patch").write_text("--- a/src/app.py\\n+++ b/src/app.py\\n@@ -1 +1 @@\\n-x = 1\\n+x = 2\\n", encoding="utf-8")
(run_dir / "reports" / "apply-plan.json").write_text(json.dumps({"schema": 1, "patch": "work/change.patch"}), encoding="utf-8")

# 3) goal-corrupt (broken state.json -> tests S2 goalError surfacing)
s3 = GoalStore(proj, "goal-corrupt")
s3.root.mkdir(parents=True, exist_ok=True)
s3.goal_path.write_text(json.dumps(base_goal), encoding="utf-8")
s3.state_path.write_text("{corrupt", encoding="utf-8")

print(json.dumps({"standalone": standalone, "goalMake": goal_make_sub}))
`;
    const boot = spawnSync(PYTHON_BIN, ["-c", bootstrapPy], {
      cwd: codeRoot,
      encoding: "utf8",
    });
    assert.equal(boot.status, 0, boot.stderr);
    const { standalone, goalMake } = JSON.parse(boot.stdout.trim());

    const guiMod = loadMainExport();
    let impl;
    const ac = new AbortController();
    await guiMod.main({
      options: { repoRoot: scratch, pythonBin: PYTHON_BIN },
      signal: ac.signal,
      serverEndpoints: { get: () => undefined },
      provide(_t, i) {
        impl = i;
        return { dispose() {} };
      },
    });

    // B1 + B2: pollWatch on goal-make-1 reads proposal.json, deduplicates pendingCount (3, NOT 4!), and tags goalId.
    const snapMake = await impl.pollWatch(
      { lane: "test-lane", goalId: "goal-make-1" },
      { window: 1, signal: ac.signal },
    );
    assert.equal(snapMake.frontAvailable, true);
    // 2 goals waiting + 1 standalone pending (goalMake.work_item in agentd.db must NOT double-count!).
    assert.equal(snapMake.pendingCount, 3);
    assert.deepEqual(snapMake.activeGoal?.pending?.targets, ["src/app.py"]); // from proposal.json, NOT allowed.targets!
    assert.match(snapMake.activeGoal?.pending?.requestSummary || "", /Goal round 0 fix/);
    assert.deepEqual(snapMake.activeGoal?.pending?.verify, [PYTHON_BIN, "-m", "py_compile", "src/app.py"]);

    const jobForGoal = snapMake.jobs.find((j) => j.workItemId === goalMake.work_item);
    const jobStandalone = snapMake.jobs.find((j) => j.workItemId === standalone.work_item);
    assert.equal(jobForGoal?.goalId, "goal-make-1");
    assert.equal(jobStandalone?.goalId, null);

    // S2: corrupted goal surfaces explicit goalError rather than blank silence.
    const snapCorrupt = await impl.pollWatch(
      { lane: "test-lane", goalId: "goal-corrupt" },
      { window: 1, signal: ac.signal },
    );
    assert.equal(snapCorrupt.activeGoal, null);
    assert.match(snapCorrupt.goalError, /Failed to load goal goal-corrupt/);

    // B2 + patch preview check on goal-apply-1.
    const snapApply = await impl.pollWatch(
      { lane: "test-lane", goalId: "goal-apply-1" },
      { window: 1, signal: ac.signal },
    );
    assert.equal(snapApply.activeGoal?.pending?.step, "apply");
    assert.match(snapApply.activeGoal?.pending?.patchPreview || "", /\+x = 2/);

    // Safety Property G1: non-TTY CLI call to approve MUST reject without modifying state.
    const nonTtyGoal = spawnSync(
      PYTHON_BIN,
      [
        "-m", "router_runner.front", "goal", "approve",
        "--lane", "test-lane", "--goal-id", "goal-make-1",
        "--round", "0", "--step", "make", "--nonce", goalMake.nonce,
      ],
      { cwd: codeRoot, encoding: "utf8" },
    );
    assert.ok(nonTtyGoal.status === 3 || nonTtyGoal.status === 5);
    assert.match(nonTtyGoal.stdout + nonTtyGoal.stderr, /approval requires a terminal/i);

    const nonTtyChange = spawnSync(
      PYTHON_BIN,
      [
        "-m", "router_runner.front", "change", "approve",
        "--lane", "test-lane", "--work-item", standalone.work_item, "--nonce", standalone.nonce,
      ],
      { cwd: codeRoot, encoding: "utf8" },
    );
    assert.equal(nonTtyChange.status, 3);
    assert.match(nonTtyChange.stderr, /approval requires a terminal/i);

    // S1: real approveGoalStep success path (PTY-gated, writes make-decision.json + advances state).
    const okGoalAppr = await impl.approveGoalStep(
      {
        lane: "test-lane",
        goalId: "goal-make-1",
        round: 0,
        step: "make",
        nonce: goalMake.nonce,
      },
      { window: 1, signal: ac.signal },
    );
    assert.equal(okGoalAppr.ok, true, okGoalAppr.message);
    assert.equal(okGoalAppr.usedPty, true);
    assert.equal(JSON.parse(okGoalAppr.payloadJson).approved, true);
    assert.equal(
      existsSync(join(laneDir, ".magnolia", "goals", "goal-make-1", "rounds", "0", "make-decision.json")),
      true,
    );

    // Give detached spawn_once subprocess (if started) a brief beat before cleanup, or stop it cleanly.
    await new Promise((r) => setTimeout(r, 250));

    // B3: rejectGoalStep with leading '--help' succeeds via `--reason=...`.
    const rejectRes = await impl.rejectGoalStep(
      {
        lane: "test-lane",
        goalId: "goal-apply-1",
        round: 0,
        step: "apply",
        reason: "--help invalid patch",
      },
      { window: 1, signal: ac.signal },
    );
    assert.equal(rejectRes.ok, true, rejectRes.message);
    assert.equal(JSON.parse(rejectRes.payloadJson).rejected, true);
    const rejDec = JSON.parse(
      readFileSync(join(laneDir, ".magnolia", "goals", "goal-apply-1", "rounds", "0", "apply-decision.json"), "utf8"),
    );
    assert.equal(rejDec.verdict, "rejected");
    assert.equal(rejDec.reason, "--help invalid patch");

    // Main IPC approveWorkItem uses PTY and succeeds against real front._require_terminal().
    const apprRes = await impl.approveWorkItem(
      {
        lane: "test-lane",
        kind: "change",
        workItemId: standalone.work_item,
        nonce: standalone.nonce,
      },
      { window: 1, signal: ac.signal },
    );
    assert.equal(apprRes.ok, true, apprRes.message);
    assert.equal(apprRes.usedPty, true);
    assert.equal(JSON.parse(apprRes.payloadJson).state, "queued");

    // Fetch + Stop change work item cleanly.
    const fetchRes = await impl.controlWorkItem(
      { lane: "test-lane", workItemId: standalone.work_item, action: "fetch" },
      { window: 1, signal: ac.signal },
    );
    assert.equal(fetchRes.ok, true, fetchRes.message);
    assert.equal(JSON.parse(fetchRes.payloadJson).work_item.state, "queued");

    const stopWiRes = await impl.controlWorkItem(
      { lane: "test-lane", workItemId: standalone.work_item, action: "stop" },
      { window: 1, signal: ac.signal },
    );
    assert.equal(stopWiRes.ok, true, stopWiRes.message);

    // Emergency STOP goal + verify goal approve (with PTY) and resume both refuse due to STOP sentinel.
    const stopGoalRes = await impl.controlGoal(
      { lane: "test-lane", goalId: "goal-apply-1", action: "stop" },
      { window: 1, signal: ac.signal },
    );
    assert.equal(stopGoalRes.ok, true, stopGoalRes.message);
    assert.equal(
      existsSync(join(laneDir, ".magnolia", "goals", "goal-apply-1", "STOP")),
      true,
    );

    const stoppedApprove = await impl.approveGoalStep(
      {
        lane: "test-lane",
        goalId: "goal-apply-1",
        round: 0,
        step: "apply",
        nonce: "goal_nonce_12345678",
      },
      { window: 1, signal: ac.signal },
    );
    assert.equal(stoppedApprove.ok, false);
    assert.equal(stoppedApprove.usedPty, true);
    assert.equal(stoppedApprove.exitCode, 3);
    assert.match(stoppedApprove.message, /STOP exists/i);

    const resumeRefused = await impl.controlGoal(
      { lane: "test-lane", goalId: "goal-apply-1", action: "resume" },
      { window: 1, signal: ac.signal },
    );
    assert.equal(resumeRefused.ok, false);
    assert.equal(resumeRefused.exitCode, 3);
    assert.match(resumeRefused.message, /stopped/i);
  } finally {
    rmSync(scratch, { recursive: true, force: true });
  }
});

test("Phase 2 watch poll carries the metadata-only front inbox digest", () => {
  assert.ok(WATCH_POLL_PY.includes("front.digest_path()"));
  assert.ok(WATCH_POLL_PY.includes("'inboxDigest': inbox_digest"));
  const withDigest = parseWatchPollStdout(
    JSON.stringify({ ok: true, frontAvailable: true, inboxDigest: "# Front inbox digest\nunread: 1" }),
    "local",
  );
  assert.equal(withDigest.inboxDigest.includes("unread: 1"), true);
  const without = parseWatchPollStdout(JSON.stringify({ ok: true }), "local");
  assert.equal(without.inboxDigest, "");
  assert.deepEqual(without.inboxEntries, []);

  const withEntries = parseWatchPollStdout(
    JSON.stringify({
      ok: true,
      inboxEntries: [
        {
          id: "aom_1",
          category: "reply",
          lane: "talk",
          thread: "t1",
          work_item: "wi_1",
          run: "aor_1",
          at: "2026-12-07T22:00:00Z",
          path: "/tmp/reply.md",
        },
      ],
    }),
    "local",
  );
  assert.equal(withEntries.inboxEntries.length, 1);
  assert.equal(withEntries.inboxEntries[0].id, "aom_1");
  assert.equal(withEntries.inboxEntries[0].workItem, "wi_1");
  assert.equal(withEntries.inboxEntries[0].path, "/tmp/reply.md");
});

test("Phase 2 ack parser handles pretty-printed front inbox JSON and validates ids", () => {
  const pretty = JSON.stringify(
    { ok: true, unread: 0, entries: [], acked: ["aom_1"], digest: "/x" },
    null,
    2,
  );
  const parsed = parseFrontInboxAckStdout(pretty);
  assert.equal(parsed.ok, true);
  assert.equal(parsed.unread, 0);
  assert.equal(assertInboxAckId(" aom_1 "), "aom_1");
  assert.equal(
    assertInboxAckId("blocked:wi_1:2026-12-07T22:00:00.123456+00:00"),
    "blocked:wi_1:2026-12-07T22:00:00.123456+00:00",
  );
  for (const bad of ["", "-x", "a b", "a;b", "x".repeat(200)]) {
    assert.throws(() => assertInboxAckId(bad), /invalid inbox id/);
  }
});

test("Phase 2 watch poll survives a repoRoot without router_runner.front", () => {
  const root = mkdtempSync(join(tmpdir(), "magnolia-p2-no-front-"));
  try {
    mkdirSync(join(root, "opencode_cc_mem"), { recursive: true });
    const spec = buildWatchPollSpec(
      { mode: "local", repoRoot: root, pythonBin: PYTHON_BIN },
      {},
    );
    const res = spawnSync(spec.command, spec.args, {
      cwd: spec.cwd,
      input: spec.stdinText,
      encoding: "utf8",
      timeout: 30_000,
    });
    assert.equal(res.status, 0, res.stderr);
    const parsed = parseWatchPollStdout(res.stdout, "local");
    assert.equal(parsed.frontAvailable, false);
    assert.equal(parsed.inboxDigest, "");
    assert.deepEqual(parsed.inboxEntries, []);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("D2 pollWatch never falls back to another project when the requested project is unknown", async () => {
  const root = mkdtempSync(join(tmpdir(), "magnolia-watch-unknown-"));
  try {
    const code = join(root, "opencode_cc_mem");
    const rr = join(code, "router_runner");
    mkdirSync(rr, { recursive: true });
    mkdirSync(join(code, "projects", "alpha", ".magnolia"), { recursive: true });
    mkdirSync(join(code, "projects", "beta", ".magnolia"), { recursive: true });
    writeFileSync(join(rr, "__init__.py"), "", "utf8");
    writeFileSync(
      join(rr, "front.py"),
      [
        "from pathlib import Path",
        "ROOT = Path(__file__).resolve().parents[1]",
        "def lanes(root=None):",
        "    return [{'name': 'alpha', 'always_on': False, 'auto_execute': False},",
        "            {'name': 'beta', 'always_on': False, 'auto_execute': False}]",
        "def lane_project(root, lane):",
        "    p = ROOT / 'projects' / lane",
        "    if not p.is_dir(): raise FileNotFoundError(lane)",
        "    return p",
        "def inbox(): return {'entries': []}",
        "def digest_path(): return ROOT / 'digest.txt'",
        "def status(lane): return {'pending_approvals': []}",
      ].join("\n"),
      "utf8",
    );
    const target = { mode: "local", repoRoot: root, pythonBin: PYTHON_BIN };

    const unknown = await runCommandSpec(buildWatchPollSpec(target, { lane: "gamma" }));
    assert.equal(unknown.exitCode, 0, unknown.stderr);
    const parsedUnknown = parseWatchPollStdout(unknown.stdout, "local");
    assert.equal(parsedUnknown.ok, true);
    assert.equal(parsedUnknown.selectedLane, "");
    assert.deepEqual(parsedUnknown.lanes.map((l) => l.name), ["alpha", "beta"]);
    assert.match(parsedUnknown.message, /not registered for the front desk/);
    assert.equal(parsedUnknown.pendingCount, 0);
    assert.equal(parsedUnknown.goals.length, 0);
    assert.equal(parsedUnknown.jobs.length, 0);

    const known = await runCommandSpec(buildWatchPollSpec(target, { lane: "alpha" }));
    assert.equal(known.exitCode, 0, known.stderr);
    const parsedKnown = parseWatchPollStdout(known.stdout, "local");
    assert.equal(parsedKnown.selectedLane, "alpha");
    assert.equal(parsedKnown.pendingCount, 0);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("D2 pendingCount belongs to the selected project, not the sum across projects", async () => {
  const root = mkdtempSync(join(tmpdir(), "magnolia-watch-pending-"));
  try {
    const code = join(root, "opencode_cc_mem");
    const rr = join(code, "router_runner");
    mkdirSync(rr, { recursive: true });
    for (const name of ["alpha", "beta"]) {
      mkdirSync(join(code, "projects", name, ".magnolia"), { recursive: true });
    }
    writeFileSync(join(rr, "__init__.py"), "", "utf8");
    writeFileSync(
      join(rr, "front.py"),
      [
        "from pathlib import Path",
        "ROOT = Path(__file__).resolve().parents[1]",
        "def lanes(root=None):",
        "    return [{'name': 'alpha', 'always_on': False, 'auto_execute': False},",
        "            {'name': 'beta', 'always_on': True, 'auto_execute': False}]",
        "def lane_project(root, lane):",
        "    p = ROOT / 'projects' / lane",
        "    if not p.is_dir(): raise FileNotFoundError(lane)",
        "    return p",
        "def inbox(): return {'entries': []}",
        "def digest_path(): return ROOT / 'digest.txt'",
        "def status(lane):",
        "    return {'pending_approvals': [{'id': 'appr_beta'}] if lane == 'beta' else []}",
      ].join("\n"),
      "utf8",
    );
    const target = { mode: "local", repoRoot: root, pythonBin: PYTHON_BIN };

    const alpha = parseWatchPollStdout(
      (await runCommandSpec(buildWatchPollSpec(target, { lane: "alpha" }))).stdout,
      "local",
    );
    assert.equal(alpha.selectedLane, "alpha");
    assert.equal(alpha.pendingCount, 0);
    assert.equal(alpha.lanes.find((l) => l.name === "alpha")?.pendingCount, 0);
    assert.equal(alpha.lanes.find((l) => l.name === "beta")?.pendingCount, 1);

    const beta = parseWatchPollStdout(
      (await runCommandSpec(buildWatchPollSpec(target, { lane: "beta" }))).stdout,
      "local",
    );
    assert.equal(beta.selectedLane, "beta");
    assert.equal(beta.pendingCount, 1);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("D2 resolveSessionScope always binds notebookLane to the active project", () => {
  const fresh = resolveSessionScope(undefined, "xiulian");
  assert.equal(fresh.viewTab, null);
  assert.equal(fresh.artifactLane, "xiulian");
  assert.equal(fresh.selectedArtifactPath, "");
  assert.equal(fresh.notebookLane, "xiulian");

  const stale = resolveSessionScope(
    { viewTab: "notebook", artifactLane: "front", selectedArtifactPath: "runs/a.pdb" },
    "xiulian",
  );
  assert.equal(stale.viewTab, "notebook");
  assert.equal(stale.artifactLane, "xiulian");
  assert.equal(stale.selectedArtifactPath, "");
  assert.equal(stale.notebookLane, "xiulian");

  const same = resolveSessionScope(
    { viewTab: "artifacts", artifactLane: "xiulian", selectedArtifactPath: "runs/x.pdb" },
    "xiulian",
  );
  assert.equal(same.viewTab, "artifacts");
  assert.equal(same.artifactLane, "xiulian");
  assert.equal(same.selectedArtifactPath, "runs/x.pdb");
  assert.equal(same.notebookLane, "xiulian");

  const outside = resolveSessionScope(
    { viewTab: "notebook", artifactLane: "front", selectedArtifactPath: "runs/a.pdb" },
    "",
  );
  assert.equal(outside.artifactLane, "");
  assert.equal(outside.selectedArtifactPath, "");
  assert.equal(outside.notebookLane, "");
});
