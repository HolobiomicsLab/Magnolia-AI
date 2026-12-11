import {
  buildFrontCommand,
  buildTargetCommand,
  type BridgeMode,
  type BridgeTarget,
  type CommandSpec,
  type ExecResult,
} from "./bridge.js";

export type GoalStep = "make" | "apply" | "rollback";
export type GoalControlAction = "stop" | "resume";
export type WorkItemApprovalKind = "talk" | "change";
export type WorkItemControlAction = "stop" | "run" | "fetch";
export type JobStatusFilter = "all" | "pending" | "active" | "completed" | "ended_error";

/**
 * View state for one session. `notebookLane` is always the session's project:
 * it is the write path, so it must never follow a stale artifact lane.
 */
export interface SessionScopeState {
  /** Saved tab for this session, or null to keep the current tab. */
  readonly viewTab: string | null;
  readonly artifactLane: string;
  readonly selectedArtifactPath: string;
  readonly notebookLane: string;
}

export function resolveSessionScope(
  saved:
    | {
        readonly viewTab?: string;
        readonly artifactLane: string;
        readonly selectedArtifactPath: string;
      }
    | undefined,
  project: string,
): SessionScopeState {
  const sameProject = Boolean(saved && saved.artifactLane === project);
  return {
    viewTab: saved?.viewTab ?? null,
    artifactLane: sameProject && saved ? saved.artifactLane : project,
    selectedArtifactPath: sameProject && saved ? saved.selectedArtifactPath : "",
    notebookLane: project,
  };
}

export interface WatchLaneInfo {
  readonly name: string;
  readonly alwaysOn: boolean;
  readonly autoExecute: boolean;
  readonly loopRunning: boolean;
  readonly loopPid: number | null;
  readonly goalCount: number;
  readonly pendingCount: number;
}

export interface WatchGoalListItem {
  readonly goalId: string;
  readonly phase: string;
  readonly round: number;
  readonly bestScore: number | null;
  readonly pendingStep: string | null;
  readonly stopped: boolean;
}

export interface WatchMetricInfo {
  readonly name: string;
  readonly direction: string;
  readonly target: number | null;
  readonly value: number | null;
}

export interface WatchBudgetUsage {
  readonly tokens: number;
  readonly costUsd: number;
  readonly wallMinutes: number;
  readonly jobs: number;
}

export interface WatchBudgetCaps {
  readonly maxRounds: number;
  readonly maxTokens: number;
  readonly maxCostUsd: number;
  readonly maxWallMinutes: number;
  readonly maxJobs: number;
}

export interface WatchKillCounters {
  readonly noProgressRounds: number;
  readonly repeatedFailures: number;
  readonly goalTestFailures: number;
}

export interface WatchPendingGoalApproval {
  readonly kind: "goal";
  readonly lane: string;
  readonly goalId: string;
  readonly round: number;
  readonly step: GoalStep;
  readonly workItem: string;
  readonly nonce: string;
  readonly contentHash: string;
  readonly targets: readonly string[];
  readonly verify: readonly string[];
  readonly requestSummary: string;
  readonly patchPreview: string;
  readonly patchTruncated: boolean;
}

export interface WatchRoundStepSummary {
  readonly workItem: string;
  readonly outcome: string;
  readonly error: string;
}

export interface WatchRoundRecord {
  readonly round: number;
  readonly decision: string;
  readonly kill: string | null;
  readonly goalTestExit: number | null;
  readonly metricValue: number | null;
  readonly make: WatchRoundStepSummary | null;
  readonly apply: WatchRoundStepSummary | null;
  readonly rollback: WatchRoundStepSummary | null;
  readonly tokens: number;
  readonly costUsd: number;
  readonly wallMinutes: number;
  readonly jobs: number;
}

export interface WatchKillLedgerEntry {
  readonly rule: string;
  readonly round: number;
  readonly condition: string;
  readonly evidence: string;
}

export interface WatchGoalDetail {
  readonly goalId: string;
  readonly goalText: string;
  readonly phase: string;
  readonly round: number;
  readonly stopped: boolean;
  readonly lastDecision: string | null;
  readonly bestScore: number | null;
  readonly bestRound: number | null;
  readonly filesAtBest: boolean | null;
  readonly metric: WatchMetricInfo | null;
  readonly goalTestExit: number | null;
  readonly budgetUsed: WatchBudgetUsage;
  readonly budgetCaps: WatchBudgetCaps;
  readonly counters: WatchKillCounters;
  readonly killCaps: WatchKillCounters;
  readonly pending: WatchPendingGoalApproval | null;
  readonly rounds: readonly WatchRoundRecord[];
  readonly killLedger: readonly WatchKillLedgerEntry[];
  readonly driverLogTail: string;
  readonly testLogTail: string;
}

export interface WatchJobItem {
  readonly workItemId: string;
  readonly kind: "change" | "talk";
  readonly protocol: string;
  readonly state: string;
  readonly outcome: string;
  readonly createdAt: string;
  readonly updatedAt: string;
  readonly targets: readonly string[];
  readonly ofWorkItem: string;
  readonly goalId: string | null;
  readonly pendingNonce: string | null;
  readonly contentHash: string;
  readonly campaignDir: string;
  readonly reportPath: string;
  readonly patchPath: string;
  readonly patchPreview: string;
  readonly patchTruncated: boolean;
  readonly logTail: string;
}

export interface WatchInboxEntry {
  readonly id: string;
  readonly category: string;
  readonly lane: string;
  readonly thread: string;
  readonly workItem: string;
  readonly run: string;
  readonly at: string;
  readonly path: string;
}

export interface PollWatchResult {
  readonly ok: boolean;
  readonly checkedAt: string;
  readonly mode: BridgeMode;
  readonly frontAvailable: boolean;
  readonly message: string;
  readonly selectedLane: string;
  readonly lanes: readonly WatchLaneInfo[];
  readonly goals: readonly WatchGoalListItem[];
  readonly activeGoal: WatchGoalDetail | null;
  readonly goalError: string;
  readonly jobs: readonly WatchJobItem[];
  readonly totalJobs: number;
  readonly pendingCount: number;
  /** Metadata-only front inbox digest (Phase 2 completion surface). */
  readonly inboxDigest: string;
  readonly inboxEntries: readonly WatchInboxEntry[];
}

export interface WatchActionResult {
  readonly ok: boolean;
  readonly action: string;
  readonly exitCode: number;
  readonly usedPty: boolean;
  readonly message: string;
  readonly payloadJson: string;
}

const IDENTIFIER_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/;
const NONCE_RE = /^[A-Za-z0-9._-]{8,128}$/;

export function assertIdentifier(value: string, label: string): string {
  const trimmed = value.trim();
  if (!IDENTIFIER_RE.test(trimmed) || trimmed.includes("..")) {
    throw new Error(`Invalid ${label}: expected [A-Za-z0-9][A-Za-z0-9._-]* without '..'`);
  }
  return trimmed;
}

export function assertNonce(value: string): string {
  const trimmed = value.trim();
  if (!NONCE_RE.test(trimmed) || trimmed.startsWith("-")) {
    throw new Error("Invalid nonce format");
  }
  return trimmed;
}

export function assertRound(value: number): number {
  if (!Number.isInteger(value) || value < 0 || value > 10_000) {
    throw new Error(`Invalid round number: ${value}`);
  }
  return value;
}

export function assertGoalStep(value: string): GoalStep {
  if (value === "make" || value === "apply" || value === "rollback") {
    return value;
  }
  throw new Error(`Invalid goal step: ${value}`);
}

export function normalizeReason(raw?: string): string {
  if (!raw) return "";
  return raw.replace(/[\0\r\n]+/g, " ").trim().slice(0, 400);
}

export function buildWatchPollSpec(
  target: BridgeTarget,
  params: {
    readonly lane?: string;
    readonly goalId?: string;
    readonly statusFilter?: JobStatusFilter;
  },
): CommandSpec {
  const lane = params.lane?.trim() ? assertIdentifier(params.lane, "lane") : "";
  const goalId = params.goalId?.trim() ? assertIdentifier(params.goalId, "goalId") : "";
  const filter = params.statusFilter || "all";
  return buildTargetCommand(
    target,
    [
      target.pythonBin,
      "-",
      "stdin",
      lane,
      goalId,
      filter,
    ],
    { requirePty: false, stdinText: WATCH_POLL_PY },
  );
}

// Safety Property G1: human approvals MUST allocate a real PTY stdin (`requirePty: true`).
export function buildApproveGoalSpec(
  target: BridgeTarget,
  params: {
    readonly lane: string;
    readonly goalId: string;
    readonly round: number;
    readonly step: GoalStep;
    readonly nonce: string;
  },
): CommandSpec {
  const lane = assertIdentifier(params.lane, "lane");
  const goalId = assertIdentifier(params.goalId, "goalId");
  const round = assertRound(params.round);
  const step = assertGoalStep(params.step);
  const nonce = assertNonce(params.nonce);
  return buildFrontCommand(
    target,
    [
      "goal",
      "approve",
      "--lane",
      lane,
      "--goal-id",
      goalId,
      "--round",
      String(round),
      "--step",
      step,
      "--nonce",
      nonce,
    ],
    { requirePty: true },
  );
}

export function buildRejectGoalSpec(
  target: BridgeTarget,
  params: {
    readonly lane: string;
    readonly goalId: string;
    readonly round: number;
    readonly step?: GoalStep;
    readonly reason?: string;
  },
): CommandSpec {
  const lane = assertIdentifier(params.lane, "lane");
  const goalId = assertIdentifier(params.goalId, "goalId");
  const round = assertRound(params.round);
  const argv = [
    "goal",
    "reject",
    "--lane",
    lane,
    "--goal-id",
    goalId,
    "--round",
    String(round),
  ];
  if (params.step) {
    argv.push("--step", assertGoalStep(params.step));
  }
  const reason = normalizeReason(params.reason);
  if (reason) {
    argv.push(`--reason=${reason}`);
  }
  return buildFrontCommand(target, argv, { requirePty: false });
}

export function buildControlGoalSpec(
  target: BridgeTarget,
  params: {
    readonly lane: string;
    readonly goalId: string;
    readonly action: GoalControlAction;
  },
): CommandSpec {
  const lane = assertIdentifier(params.lane, "lane");
  const goalId = assertIdentifier(params.goalId, "goalId");
  if (params.action !== "stop" && params.action !== "resume") {
    throw new Error(`Unsupported goal action: ${String(params.action)}`);
  }
  return buildFrontCommand(
    target,
    ["goal", params.action, "--lane", lane, "--goal-id", goalId],
    { requirePty: false },
  );
}

// Safety Property G1: work-item approvals MUST allocate a real PTY stdin (`requirePty: true`).
export function buildApproveWorkItemSpec(
  target: BridgeTarget,
  params: {
    readonly lane: string;
    readonly kind: WorkItemApprovalKind;
    readonly workItemId: string;
    readonly nonce: string;
  },
): CommandSpec {
  const lane = assertIdentifier(params.lane, "lane");
  const workItemId = assertIdentifier(params.workItemId, "workItemId");
  const nonce = assertNonce(params.nonce);
  const prefix =
    params.kind === "change" ? ["change", "approve"] : params.kind === "talk" ? ["approve"] : null;
  if (!prefix) {
    throw new Error(`Unsupported work-item approval kind: ${String(params.kind)}`);
  }
  return buildFrontCommand(
    target,
    [...prefix, "--lane", lane, "--work-item", workItemId, "--nonce", nonce],
    { requirePty: true },
  );
}

export function buildControlWorkItemSpec(
  target: BridgeTarget,
  params: {
    readonly lane: string;
    readonly workItemId: string;
    readonly action: WorkItemControlAction;
  },
): CommandSpec {
  const lane = assertIdentifier(params.lane, "lane");
  const workItemId = assertIdentifier(params.workItemId, "workItemId");
  const sub =
    params.action === "stop"
      ? "stop"
      : params.action === "run"
        ? "run"
        : params.action === "fetch"
          ? "status"
          : null;
  if (!sub) {
    throw new Error(`Unsupported work-item action: ${String(params.action)}`);
  }
  return buildFrontCommand(
    target,
    ["change", sub, "--lane", lane, "--work-item", workItemId],
    { requirePty: false },
  );
}

export function parseWatchActionResult(exec: ExecResult, action: string): WatchActionResult {
  const trimmed = exec.stdout.trim();
  let parsed: Record<string, unknown> | null = null;
  if (trimmed) {
    const lastLine = trimmed.split(/\r?\n/).pop() || trimmed;
    try {
      const candidate = JSON.parse(lastLine);
      if (candidate && typeof candidate === "object" && !Array.isArray(candidate)) {
        parsed = candidate as Record<string, unknown>;
      }
    } catch {
      parsed = null;
    }
  }
  const ok = exec.exitCode === 0;
  let message = "";
  if (parsed && typeof parsed.error === "string" && parsed.error.trim()) {
    message = parsed.error.trim();
  } else if (!ok) {
    message = exec.stderr.trim() || trimmed || `${action} exited with code ${exec.exitCode}`;
  } else {
    message = `${action} succeeded`;
  }
  return {
    ok,
    action,
    exitCode: exec.exitCode,
    usedPty: exec.usedPty,
    message,
    payloadJson: parsed ? JSON.stringify(parsed, null, 2) : trimmed,
  };
}

// Pure ASCII Python snapshot collector run inside `<repoRoot>/opencode_cc_mem`.
// Inspects lanes, goal stores (`front_goal`), Depth 1 `always_on` status, and
// Depth 3b `agentd.db` work items/patches/logs cleanly without touching state.
const WATCH_POLL_LINES = [
  "import importlib.util, json, os, pathlib, re, sqlite3, sys",
  "from datetime import datetime, timezone",
  "",
  "cwd = pathlib.Path.cwd()",
  "if str(cwd) not in sys.path:",
  "    sys.path.insert(0, str(cwd))",
  "",
  "lane_arg = sys.argv[2] if len(sys.argv) > 2 else ''",
  "goal_arg = sys.argv[3] if len(sys.argv) > 3 else ''",
  "status_filter = sys.argv[4] if len(sys.argv) > 4 else 'all'",
  "checked_at = datetime.now(timezone.utc).isoformat(timespec='seconds')",
  "",
  "def _tail_text(path, max_lines=60, max_bytes=8192):",
  "    try:",
  "        if not path.is_file():",
  "            return ''",
  "        size = path.stat().st_size",
  "        with path.open('rb') as fh:",
  "            if size > max_bytes:",
  "                fh.seek(size - max_bytes)",
  "            raw = fh.read()",
  "        text = raw.decode('utf-8', errors='replace')",
  "        lines = text.splitlines()",
  "        if len(lines) > max_lines:",
  "            lines = lines[-max_lines:]",
  "        return '\\n'.join(lines)",
  "    except OSError:",
  "        return ''",
  "",
  "def _read_json(path):",
  "    try:",
  "        data = json.loads(path.read_text(encoding='utf-8'))",
  "        return data if isinstance(data, dict) else {}",
  "    except Exception:",
  "        return {}",
  "",
  "def _num(val, default=0.0):",
  "    return float(val) if isinstance(val, (int, float)) and not isinstance(val, bool) else default",
  "",
  "def _opt_num(val):",
  "    return float(val) if isinstance(val, (int, float)) and not isinstance(val, bool) else None",
  "",
  "def _int(val, default=0):",
  "    return int(val) if isinstance(val, (int, float)) and not isinstance(val, bool) else default",
  "",
  "def _parse_scope(scope_str):",
  "    out = {'targets': [], 'verify': [], 'of_work_item': ''}",
  "    if not isinstance(scope_str, str) or not scope_str:",
  "        return out",
  "    for part in scope_str.split(';'):",
  "        seg = part.strip()",
  "        if seg.startswith('targets='):",
  "            raw = seg[8:].strip()",
  "            out['targets'] = [x.strip() for x in raw.split(',') if x.strip()]",
  "        elif seg.startswith('of_work_item='):",
  "            out['of_work_item'] = seg[13:].strip()",
  "        elif seg.startswith('verify='):",
  "            try:",
  "                v = json.loads(seg[7:].strip())",
  "                if isinstance(v, list):",
  "                    out['verify'] = [str(x) for x in v]",
  "            except Exception:",
  "                pass",
  "    return out",
  "",
  "def _read_patch_from_run(run_dir, max_bytes=12288):",
  "    try:",
  "        r_real = run_dir.resolve()",
  "        plan = _read_json(r_real / 'reports' / 'apply-plan.json')",
  "        rel = plan.get('patch')",
  "        if not isinstance(rel, str) or not rel.strip():",
  "            return '', False, ''",
  "        p = (r_real / rel).resolve()",
  "        if r_real not in p.parents or not p.is_file():",
  "            return '', False, ''",
  "        data = p.read_bytes()",
  "        truncated = len(data) > max_bytes",
  "        if truncated:",
  "            data = data[:max_bytes]",
  "        return data.decode('utf-8', errors='replace'), truncated, str(p)",
  "    except Exception:",
  "        return '', False, ''",
  "",
  "def _find_run_dir(project_dir, wi):",
  "    if not wi:",
  "        return None",
  "    runs_dir = project_dir / 'runs'",
  "    if not runs_dir.is_dir():",
  "        return None",
  "    try:",
  "        matches = sorted([p for p in runs_dir.iterdir() if p.is_dir() and wi in p.name], reverse=True)",
  "        for cand in matches:",
  "            if (cand / 'reports' / 'apply-plan.json').is_file() or (cand / 'control' / 'campaign.json').is_file():",
  "                return cand",
  "        return matches[0] if matches else None",
  "    except OSError:",
  "        return None",
  "",
  "try:",
  "    front_available = importlib.util.find_spec('router_runner.front') is not None",
  "except ModuleNotFoundError:",
  "    front_available = False",
  "if not front_available:",
  "    print(json.dumps({",
  "        'ok': True,",
  "        'checkedAt': checked_at,",
  "        'frontAvailable': False,",
  "        'message': 'router_runner.front not available in this repoRoot',",
  "        'selectedLane': '',",
  "        'lanes': [],",
  "        'goals': [],",
  "        'activeGoal': None,",
  "        'goalError': '',",
  "        'jobs': [],",
  "        'totalJobs': 0,",
  "        'pendingCount': 0,",
  "        'inboxDigest': '',",
  "        'inboxEntries': [],",
  "    }))",
  "    raise SystemExit(0)",
  "",
  "from router_runner import front",
  "# Read-only listing: front.inbox() never acks; acks are explicit actions.",
  "try:",
  "    inbox_entries = front.inbox().get('entries', [])",
  "except Exception:",
  "    inbox_entries = []",
  "try:",
  "    inbox_digest = front.digest_path().read_text(encoding='utf-8')",
  "except Exception:",
  "    inbox_digest = ''",
  "has_front_goal = importlib.util.find_spec('router_runner.front_goal') is not None",
  "front_goal = None",
  "if has_front_goal:",
  "    from router_runner import front_goal as _fg",
  "    front_goal = _fg",
  "",
  "raw_lanes = front.lanes()",
  "lanes_out = []",
  "best_lane = ''",
  "best_score_rank = -1",
  "",
  "def _goal_work_items(proj_dir):",
  "    gdir = proj_dir / '.magnolia' / 'goals'",
  "    wi_to_goal = {}",
  "    pending_goal_wis = set()",
  "    if not gdir.is_dir():",
  "        return wi_to_goal, pending_goal_wis",
  "    for child in gdir.iterdir():",
  "        if not child.is_dir():",
  "            continue",
  "        gid = child.name",
  "        st = _read_json(child / 'state.json')",
  "        phase = str(st.get('phase') or '')",
  "        pend = st.get('pending_approval') if isinstance(st.get('pending_approval'), dict) else None",
  "        if pend and isinstance(pend.get('work_item'), str) and pend['work_item']:",
  "            wi_to_goal[pend['work_item']] = gid",
  "            if phase.startswith('waiting_'):",
  "                pending_goal_wis.add(pend['work_item'])",
  "        b_map = _read_json(child / 'backend' / 'work-items.json')",
  "        for v in b_map.values():",
  "            if isinstance(v, dict) and isinstance(v.get('work_item'), str) and v['work_item']:",
  "                wi_to_goal[v['work_item']] = gid",
  "        rounds_dir = child / 'rounds'",
  "        if rounds_dir.is_dir():",
  "            for rdir in rounds_dir.iterdir():",
  "                if not rdir.is_dir():",
  "                    continue",
  "                for step_name in ('make', 'apply', 'rollback'):",
  "                    ap = _read_json(rdir / f'{step_name}-approval.json')",
  "                    if isinstance(ap.get('work_item'), str) and ap['work_item']:",
  "                        wi_to_goal[ap['work_item']] = gid",
  "                rec = _read_json(rdir / 'record.json')",
  "                for step_name in ('make', 'apply', 'rollback'):",
  "                    s = rec.get(step_name)",
  "                    if isinstance(s, dict) and isinstance(s.get('work_item'), str) and s['work_item']:",
  "                        wi_to_goal[s['work_item']] = gid",
  "    return wi_to_goal, pending_goal_wis",
  "",
  "def _count_pending_agentd(proj_dir, exclude_wis=()):",
  "    db = proj_dir / '.magnolia' / 'agentd.db'",
  "    if not db.is_file():",
  "        return 0",
  "    excl = set(exclude_wis)",
  "    try:",
  "        conn = sqlite3.connect(f'file:{db}?mode=ro', uri=True)",
  "        try:",
  "            rows = conn.execute(\"SELECT DISTINCT a.work_item_id FROM approvals a JOIN work_items w ON w.work_item_id = a.work_item_id WHERE a.state = 'pending' AND w.state IN ('candidate', 'pending', 'waiting_human')\").fetchall()",
  "            return sum(1 for row in rows if row[0] not in excl)",
  "        finally:",
  "            conn.close()",
  "    except Exception:",
  "        return 0",
  "",
  "def _lane_goals(proj_dir):",
  "    gdir = proj_dir / '.magnolia' / 'goals'",
  "    items = []",
  "    if not gdir.is_dir():",
  "        return items",
  "    for child in gdir.iterdir():",
  "        if not child.is_dir():",
  "            continue",
  "        sp = child / 'state.json'",
  "        gp = child / 'goal.json'",
  "        if not (sp.is_file() and gp.is_file()):",
  "            continue",
  "        st = _read_json(sp)",
  "        phase = str(st.get('phase') or 'unknown')",
  "        pending_obj = st.get('pending_approval') if isinstance(st.get('pending_approval'), dict) else None",
  "        pending_step = str(pending_obj.get('step')) if (phase.startswith('waiting_') and pending_obj and pending_obj.get('step')) else None",
  "        stopped = (child / 'STOP').is_file()",
  "        try:",
  "            mtime = sp.stat().st_mtime",
  "        except OSError:",
  "            mtime = 0.0",
  "        is_wait = 1 if phase.startswith('waiting_') else 0",
  "        is_active = 1 if phase not in ('completed', 'stopped', 'killed') else 0",
  "        items.append((is_wait, is_active, mtime, {",
  "            'goalId': child.name,",
  "            'phase': phase,",
  "            'round': _int(st.get('round'), 0),",
  "            'bestScore': _opt_num(st.get('best_score')),",
  "            'pendingStep': pending_step,",
  "            'stopped': stopped,",
  "        }))",
  "    items.sort(key=lambda t: (t[0], t[1], t[2]), reverse=True)",
  "    return [t[3] for t in items]",
  "",
  "lane_meta = {}",
  "for item in raw_lanes:",
  "    name = str(item.get('name') or '')",
  "    if not name:",
  "        continue",
  "    try:",
  "        pdir = front.lane_project(None, name)",
  "    except Exception:",
  "        continue",
  "    glist = _lane_goals(pdir)",
  "    wi_to_goal, pending_goal_wis = _goal_work_items(pdir)",
  "    goal_pending = sum(1 for g in glist if g['pendingStep'] is not None)",
  "    agentd_pending = _count_pending_agentd(pdir, exclude_wis=set(wi_to_goal.keys()) | pending_goal_wis)",
  "    talk_pending = 0",
  "    if item.get('always_on'):",
  "        try:",
  "            st = front.status(name)",
  "            talk_pending = len(st.get('pending_approvals') or [])",
  "        except Exception:",
  "            talk_pending = 0",
  "    pending_total = max(goal_pending, 0) + agentd_pending + talk_pending",
  "    entry = {",
  "        'name': name,",
  "        'alwaysOn': bool(item.get('always_on')),",
  "        'autoExecute': bool(item.get('auto_execute')),",
  "        'loopRunning': bool(item.get('loop_running')),",
  "        'loopPid': int(item['loop_pid']) if isinstance(item.get('loop_pid'), int) else None,",
  "        'goalCount': len(glist),",
  "        'pendingCount': pending_total,",
  "    }",
  "    lanes_out.append(entry)",
  "    lane_meta[name] = (pdir, glist, entry, wi_to_goal)",
  "    rank = (1000 if pending_total > 0 else 0) + (200 if item.get('loop_running') else 0) + (50 if len(glist) > 0 else 0) + 1",
  "    if rank > best_score_rank:",
  "        best_score_rank = rank",
  "        best_lane = name",
  "",
  "selected_lane = ''",
  "if lane_arg:",
  "    if lane_arg in lane_meta:",
  "        selected_lane = lane_arg",
  "else:",
  "    selected_lane = best_lane",
  "if not selected_lane:",
  "    print(json.dumps({",
  "        'ok': True,",
  "        'checkedAt': checked_at,",
  "        'frontAvailable': True,",
  "        'message': 'No Magnolia projects found under projects/' if not lanes_out else f'Project {lane_arg} is not registered for the front desk',",
  "        'selectedLane': '',",
  "        'lanes': lanes_out,",
  "        'goals': [],",
  "        'activeGoal': None,",
  "        'goalError': '',",
  "        'jobs': [],",
  "        'totalJobs': 0,",
  "        'pendingCount': 0,",
  "        'inboxDigest': inbox_digest,",
  "        'inboxEntries': inbox_entries,",
  "    }))",
  "    raise SystemExit(0)",
  "",
  "proj_dir, goals_out, lane_entry, selected_wi_to_goal = lane_meta[selected_lane]",
  "goal_ids = [g['goalId'] for g in goals_out]",
  "selected_goal_id = goal_arg if (goal_arg and goal_arg in goal_ids) else (goal_ids[0] if goal_ids else '')",
  "",
  "active_goal = None",
  "goal_error = ''",
  "if selected_goal_id and front_goal is not None:",
  "    try:",
  "        gs = front_goal.goal_status(selected_lane, selected_goal_id)",
  "        gl = front_goal.goal_log(selected_lane, selected_goal_id)",
  "        store_dir = proj_dir / '.magnolia' / 'goals' / selected_goal_id",
  "        goal_def = _read_json(store_dir / 'goal.json')",
  "        budget_def = goal_def.get('budget') if isinstance(goal_def.get('budget'), dict) else {}",
  "        kill_def = goal_def.get('kill') if isinstance(goal_def.get('kill'), dict) else {}",
  "        gtest_def = goal_def.get('goal_test') if isinstance(goal_def.get('goal_test'), dict) else {}",
  "        metric_def = gtest_def.get('metric') if isinstance(gtest_def.get('metric'), dict) else {}",
  "        gt_state = gs.get('goal_test') if isinstance(gs.get('goal_test'), dict) else {}",
  "        gt_metric = gt_state.get('metric') if isinstance(gt_state.get('metric'), dict) else {}",
  "        metric_out = None",
  "        if metric_def or gt_metric:",
  "            metric_out = {",
  "                'name': str(gt_metric.get('name') or metric_def.get('name') or 'metric'),",
  "                'direction': str(gt_metric.get('direction') or metric_def.get('direction') or 'min'),",
  "                'target': _opt_num(gt_metric.get('target') if 'target' in gt_metric else metric_def.get('target')),",
  "                'value': _opt_num(gt_metric.get('value')),",
  "            }",
  "        bu = gs.get('budget_used') if isinstance(gs.get('budget_used'), dict) else {}",
  "        ct = gs.get('counters') if isinstance(gs.get('counters'), dict) else {}",
  "        pending_out = None",
  "        raw_pend = gs.get('pending')",
  "        if isinstance(raw_pend, dict) and raw_pend.get('step') in ('make', 'apply', 'rollback'):",
  "            p_round = _int(raw_pend.get('round'), _int(gs.get('round'), 0))",
  "            p_step = str(raw_pend.get('step'))",
  "            p_wi = str(raw_pend.get('work_item') or '')",
  "            round_dir = store_dir / 'rounds' / str(p_round)",
  "            prop_raw = _read_json(round_dir / 'proposal.json')",
  "            req_data = prop_raw.get('request') if isinstance(prop_raw.get('request'), dict) else prop_raw",
  "            if not req_data:",
  "                req_data = _read_json(round_dir / f'{p_step}-request.json')",
  "            allowed_def = goal_def.get('allowed') if isinstance(goal_def.get('allowed'), dict) else {}",
  "            p_targets = [str(x) for x in req_data['targets']] if isinstance(req_data.get('targets'), list) else []",
  "            p_verify = [str(x) for x in req_data['verify']] if isinstance(req_data.get('verify'), list) else []",
  "            req_title = str(req_data.get('title') or '').strip()",
  "            req_body = str(req_data.get('request') or '').strip()",
  "            req_summary = (f'{req_title}\\n\\n{req_body}' if (req_title and req_body) else (req_title or req_body))[:1200]",
  "            patch_prev, patch_trunc = '', False",
  "            if p_step in ('apply', 'rollback'):",
  "                make_appr = _read_json(round_dir / 'make-approval.json')",
  "                make_wi = str(make_appr.get('work_item') or '')",
  "                rdir = _find_run_dir(proj_dir, make_wi)",
  "                if rdir is not None:",
  "                    patch_prev, patch_trunc, _ = _read_patch_from_run(rdir)",
  "            if (not p_targets or not p_verify) and p_wi:",
  "                dbp = proj_dir / '.magnolia' / 'agentd.db'",
  "                if dbp.is_file():",
  "                    c2 = None",
  "                    try:",
  "                        c2 = sqlite3.connect(f'file:{dbp}?mode=ro', uri=True)",
  "                        row = c2.execute('SELECT scope FROM work_items WHERE work_item_id = ?', (p_wi,)).fetchone()",
  "                        if row:",
  "                            sc = _parse_scope(row[0])",
  "                            if not p_targets and sc['targets']:",
  "                                p_targets = sc['targets']",
  "                            if not p_verify and sc['verify']:",
  "                                p_verify = sc['verify']",
  "                    except Exception:",
  "                        pass",
  "                    finally:",
  "                        if c2 is not None:",
  "                            c2.close()",
  "            if not p_targets and isinstance(allowed_def.get('targets'), list):",
  "                p_targets = [str(x) for x in allowed_def['targets']]",
  "            pending_out = {",
  "                'kind': 'goal',",
  "                'lane': selected_lane,",
  "                'goalId': selected_goal_id,",
  "                'round': p_round,",
  "                'step': p_step,",
  "                'workItem': p_wi,",
  "                'nonce': str(raw_pend.get('nonce') or ''),",
  "                'contentHash': str(raw_pend.get('content_hash') or ''),",
  "                'targets': p_targets,",
  "                'verify': p_verify,",
  "                'requestSummary': req_summary,",
  "                'patchPreview': patch_prev,",
  "                'patchTruncated': patch_trunc,",
  "            }",
  "        rounds_out = []",
  "        for rec in (gl.get('rounds') or []):",
  "            if not isinstance(rec, dict):",
  "                continue",
  "            def _step_sum(name):",
  "                s = rec.get(name)",
  "                if not isinstance(s, dict):",
  "                    return None",
  "                res = s.get('result') if isinstance(s.get('result'), dict) else {}",
  "                return {",
  "                    'workItem': str(s.get('work_item') or ''),",
  "                    'outcome': str(res.get('outcome') or ('pending' if s.get('approval') else '')),",
  "                    'error': str(res.get('error') or ''),",
  "                }",
  "            rgt = rec.get('goal_test') if isinstance(rec.get('goal_test'), dict) else {}",
  "            rm = rgt.get('metric') if isinstance(rgt.get('metric'), dict) else {}",
  "            rbu = rec.get('budget_used') if isinstance(rec.get('budget_used'), dict) else {}",
  "            rounds_out.append({",
  "                'round': _int(rec.get('round'), 0),",
  "                'decision': str(rec.get('decision') or ''),",
  "                'kill': str(rec['kill']) if rec.get('kill') is not None else None,",
  "                'goalTestExit': _int(rgt['exit']) if isinstance(rgt.get('exit'), int) else None,",
  "                'metricValue': _opt_num(rm.get('value')),",
  "                'make': _step_sum('make'),",
  "                'apply': _step_sum('apply'),",
  "                'rollback': _step_sum('rollback'),",
  "                'tokens': _int(rbu.get('tokens'), 0),",
  "                'costUsd': _num(rbu.get('cost_usd'), 0.0),",
  "                'wallMinutes': _num(rbu.get('wall_minutes'), 0.0),",
  "                'jobs': _int(rbu.get('jobs'), 0),",
  "            })",
  "        kill_out = []",
  "        for kl in (gl.get('kill_ledger') or []):",
  "            if not isinstance(kl, dict):",
  "                continue",
  "            kill_out.append({",
  "                'rule': str(kl.get('rule') or ''),",
  "                'round': _int(kl.get('round'), 0),",
  "                'condition': str(kl.get('condition') or ''),",
  "                'evidence': str(kl.get('evidence') or ''),",
  "            })",
  "        cur_r = _int(gs.get('round'), 0)",
  "        test_tail = ''",
  "        for r_try in (cur_r, max(0, cur_r - 1)):",
  "            so = _tail_text(store_dir / 'rounds' / str(r_try) / 'goal-test.stdout.log', 40, 4096)",
  "            se = _tail_text(store_dir / 'rounds' / str(r_try) / 'goal-test.stderr.log', 40, 4096)",
  "            if so or se:",
  "                parts = []",
  "                if so: parts.append(so)",
  "                if se: parts.append('[stderr]\\n' + se)",
  "                test_tail = '\\n'.join(parts)",
  "                break",
  "        active_goal = {",
  "            'goalId': selected_goal_id,",
  "            'goalText': str(goal_def.get('goal') or ''),",
  "            'phase': str(gs.get('phase') or 'unknown'),",
  "            'round': cur_r,",
  "            'stopped': (store_dir / 'STOP').is_file(),",
  "            'lastDecision': str(gs['last_decision']) if gs.get('last_decision') is not None else None,",
  "            'bestScore': _opt_num(gs.get('best_score')),",
  "            'bestRound': _int(gs['best_round']) if isinstance(gs.get('best_round'), int) else None,",
  "            'filesAtBest': bool(gs['files_at_best']) if isinstance(gs.get('files_at_best'), bool) else None,",
  "            'metric': metric_out,",
  "            'goalTestExit': _int(gt_state['exit']) if isinstance(gt_state.get('exit'), int) else None,",
  "            'budgetUsed': {",
  "                'tokens': _int(bu.get('tokens'), 0),",
  "                'costUsd': _num(bu.get('cost_usd'), 0.0),",
  "                'wallMinutes': _num(bu.get('wall_minutes'), 0.0),",
  "                'jobs': _int(bu.get('jobs'), 0),",
  "            },",
  "            'budgetCaps': {",
  "                'maxRounds': _int(budget_def.get('max_rounds'), 6),",
  "                'maxTokens': _int(budget_def.get('max_tokens'), 200000),",
  "                'maxCostUsd': _num(budget_def.get('max_cost_usd'), 0.5),",
  "                'maxWallMinutes': _num(budget_def.get('max_wall_minutes'), 120.0),",
  "                'maxJobs': _int(budget_def.get('max_jobs'), 18),",
  "            },",
  "            'counters': {",
  "                'noProgressRounds': _int(ct.get('no_progress_rounds'), 0),",
  "                'repeatedFailures': _int(ct.get('repeated_failures'), 0),",
  "                'goalTestFailures': _int(ct.get('goal_test_failures'), 0),",
  "            },",
  "            'killCaps': {",
  "                'noProgressRounds': _int(kill_def.get('no_progress_rounds'), 3),",
  "                'repeatedFailures': _int(kill_def.get('repeated_failures'), 2),",
  "                'goalTestFailures': _int(kill_def.get('goal_test_failures'), 2),",
  "            },",
  "            'pending': pending_out,",
  "            'rounds': rounds_out,",
  "            'killLedger': kill_out,",
  "            'driverLogTail': _tail_text(store_dir / 'driver.log', 60, 8192),",
  "            'testLogTail': test_tail,",
  "        }",
  "    except Exception as exc:",
  "        active_goal = None",
  "        goal_error = f'Failed to load goal {selected_goal_id}: {exc}'",
  "",
  "all_jobs = []",
  "agentd_db = proj_dir / '.magnolia' / 'agentd.db'",
  "if agentd_db.is_file():",
  "    try:",
  "        conn = sqlite3.connect(f'file:{agentd_db}?mode=ro', uri=True)",
  "        conn.row_factory = sqlite3.Row",
  "        try:",
  "            rows = conn.execute('SELECT work_item_id, protocol, state, outcome, scope, created_at, updated_at FROM work_items ORDER BY updated_at DESC, created_at DESC LIMIT 60').fetchall()",
  "            for r in rows:",
  "                wi = str(r['work_item_id'])",
  "                sc = _parse_scope(r['scope'])",
  "                appr = conn.execute('SELECT state, nonce, content_hash FROM approvals WHERE work_item_id = ? ORDER BY approval_id DESC LIMIT 1', (wi,)).fetchone()",
  "                eff = conn.execute(\"SELECT receipt FROM effects WHERE work_item_id = ? AND kind = 'campaign_run' ORDER BY effect_id DESC LIMIT 1\", (wi,)).fetchone()",
  "                receipt = {}",
  "                if eff and eff['receipt']:",
  "                    try:",
  "                        rec_json = json.loads(eff['receipt'])",
  "                        if isinstance(rec_json, dict):",
  "                            receipt = rec_json",
  "                    except Exception:",
  "                        pass",
  "                pend_nonce = str(appr['nonce']) if (appr and appr['state'] == 'pending' and r['state'] in ('candidate', 'pending', 'waiting_human')) else None",
  "                chash = str(appr['content_hash']) if (appr and appr['content_hash']) else ''",
  "                patch_prev, patch_trunc, patch_path = '', False, str(receipt.get('patch') or '')",
  "                src_wi = sc['of_work_item'] or wi",
  "                rdir = _find_run_dir(proj_dir, src_wi)",
  "                if rdir is not None:",
  "                    p_text, p_tr, p_file = _read_patch_from_run(rdir)",
  "                    if p_text:",
  "                        patch_prev, patch_trunc = p_text, p_tr",
  "                        if not patch_path:",
  "                            patch_path = p_file",
  "                log_tail = _tail_text(proj_dir / '.magnolia' / 'front' / f'{wi}.log', 40, 4096)",
  "                all_jobs.append({",
  "                    'workItemId': wi,",
  "                    'kind': 'change',",
  "                    'protocol': str(r['protocol'] or ''),",
  "                    'state': str(r['state'] or ''),",
  "                    'outcome': str(r['outcome'] or ''),",
  "                    'createdAt': str(r['created_at'] or ''),",
  "                    'updatedAt': str(r['updated_at'] or ''),",
  "                    'targets': sc['targets'],",
  "                    'ofWorkItem': sc['of_work_item'],",
  "                    'goalId': selected_wi_to_goal.get(wi),",
  "                    'pendingNonce': pend_nonce,",
  "                    'contentHash': chash,",
  "                    'campaignDir': str(receipt.get('campaign_dir') or (str(rdir) if rdir else '')),",
  "                    'reportPath': str(receipt.get('report') or receipt.get('apply_receipt') or ''),",
  "                    'patchPath': patch_path,",
  "                    'patchPreview': patch_prev,",
  "                    'patchTruncated': patch_trunc,",
  "                    'logTail': log_tail,",
  "                })",
  "        finally:",
  "            conn.close()",
  "    except Exception:",
  "        pass",
  "",
  "if lane_entry['alwaysOn']:",
  "    try:",
  "        fstatus = front.status(selected_lane)",
  "        seen_wi = {j['workItemId'] for j in all_jobs}",
  "        for pa in (fstatus.get('pending_approvals') or []):",
  "            wi = str(pa.get('work_item_id') or '')",
  "            if not wi or wi in seen_wi:",
  "                continue",
  "            all_jobs.insert(0, {",
  "                'workItemId': wi,",
  "                'kind': 'talk',",
  "                'protocol': 'always-on',",
  "                'state': 'pending',",
  "                'outcome': '',",
  "                'createdAt': '',",
  "                'updatedAt': '',",
  "                'targets': [],",
  "                'ofWorkItem': '',",
  "                'goalId': None,",
  "                'pendingNonce': str(pa.get('nonce') or ''),",
  "                'contentHash': str(pa.get('content_hash') or ''),",
  "                'campaignDir': '',",
  "                'reportPath': '',",
  "                'patchPath': '',",
  "                'patchPreview': '',",
  "                'patchTruncated': False,",
  "                'logTail': '',",
  "            })",
  "    except Exception:",
  "        pass",
  "",
  "total_jobs = len(all_jobs)",
  "def _match_filter(j):",
  "    st = j['state']",
  "    if status_filter == 'pending':",
  "        return bool(j['pendingNonce']) or st in ('candidate', 'pending', 'waiting_human')",
  "    if status_filter == 'active':",
  "        return st in ('queued', 'running')",
  "    if status_filter == 'completed':",
  "        return st == 'completed'",
  "    if status_filter == 'ended_error':",
  "        return st in ('failed', 'stopped')",
  "    return True",
  "",
  "filtered_jobs = [j for j in all_jobs if _match_filter(j)]",
  "pending_count = lane_entry['pendingCount']",
  "",
  "print(json.dumps({",
  "    'ok': True,",
  "    'checkedAt': checked_at,",
  "    'frontAvailable': True,",
  "    'message': goal_error or (f'Project {selected_lane}' + (f' / goal {selected_goal_id}' if selected_goal_id else '')),",
  "    'selectedLane': selected_lane,",
  "    'lanes': lanes_out,",
  "    'goals': goals_out,",
  "    'activeGoal': active_goal,",
  "    'goalError': goal_error,",
  "    'jobs': filtered_jobs,",
  "    'totalJobs': total_jobs,",
  "    'pendingCount': pending_count,",
  "    'inboxDigest': inbox_digest,",
  "    'inboxEntries': inbox_entries,",
  "}))",
];

export const WATCH_POLL_PY = WATCH_POLL_LINES.join("\n");
// Keep WATCH_POLL_PY strictly ASCII so `btoa()` never throws.
export const WATCH_POLL_B64 = btoa(WATCH_POLL_PY);
export const WATCH_BOOTSTRAP_EXPR =
  "import base64,sys;exec(base64.b64decode(sys.argv[1]))";

export function parseWatchPollStdout(
  stdout: string,
  mode: BridgeMode,
): PollWatchResult {
  const trimmed = stdout.trim();
  if (!trimmed) {
    throw new Error("Watch poll returned empty stdout");
  }
  const lastLine = trimmed.split(/\r?\n/).pop() || trimmed;
  const parsed = JSON.parse(lastLine) as Record<string, unknown>;
  return {
    ok: Boolean(parsed.ok ?? true),
    checkedAt:
      typeof parsed.checkedAt === "string" && parsed.checkedAt
        ? parsed.checkedAt
        : new Date().toISOString(),
    mode,
    frontAvailable: Boolean(parsed.frontAvailable),
    message: typeof parsed.message === "string" ? parsed.message : "",
    selectedLane: typeof parsed.selectedLane === "string" ? parsed.selectedLane : "",
    lanes: Array.isArray(parsed.lanes) ? (parsed.lanes as WatchLaneInfo[]) : [],
    goals: Array.isArray(parsed.goals) ? (parsed.goals as WatchGoalListItem[]) : [],
    activeGoal:
      parsed.activeGoal && typeof parsed.activeGoal === "object"
        ? (parsed.activeGoal as WatchGoalDetail)
        : null,
    goalError: typeof parsed.goalError === "string" ? parsed.goalError : "",
    jobs: Array.isArray(parsed.jobs) ? (parsed.jobs as WatchJobItem[]) : [],
    totalJobs: typeof parsed.totalJobs === "number" ? parsed.totalJobs : 0,
    pendingCount: typeof parsed.pendingCount === "number" ? parsed.pendingCount : 0,
    inboxDigest: typeof parsed.inboxDigest === "string" ? parsed.inboxDigest : "",
    inboxEntries: Array.isArray(parsed.inboxEntries)
      ? (parsed.inboxEntries as Record<string, unknown>[]).map((row) => ({
          id: typeof row.id === "string" ? row.id : "",
          category: typeof row.category === "string" ? row.category : "",
          lane: typeof row.lane === "string" ? row.lane : "",
          thread: typeof row.thread === "string" ? row.thread : "",
          workItem: typeof row.work_item === "string" ? row.work_item : "",
          run: typeof row.run === "string" ? row.run : "",
          at: typeof row.at === "string" ? row.at : "",
          path: typeof row.path === "string" ? row.path : "",
        }))
      : [],
  };
}

// '+' is required: [blocked] ids embed an ISO-8601 stamp (+00:00).
const INBOX_ACK_ID_RE = /^[A-Za-z0-9_.:+-]{1,160}$/;

/** Validated message id for `front inbox --ack`; rejects argparse-hostile ids. */
export function assertInboxAckId(id: string): string {
  const value = id.trim();
  if (!INBOX_ACK_ID_RE.test(value) || value.startsWith("-")) {
    throw new Error(`invalid inbox id: ${JSON.stringify(id).slice(0, 80)}`);
  }
  return value;
}

/**
 * `front inbox` prints pretty-printed multi-line JSON (indent=2). Parse the
 * whole payload, or the first `{`..last `}` span if a launcher prefixed text.
 */
export function parseFrontInboxAckStdout(stdout: string): {
  readonly ok: boolean;
  readonly unread: number;
  readonly message: string;
} {
  const text = stdout.trim();
  if (!text) throw new Error("front inbox returned empty stdout");
  let parsed: Record<string, unknown>;
  try {
    parsed = JSON.parse(text) as Record<string, unknown>;
  } catch {
    const start = text.indexOf("{");
    const end = text.lastIndexOf("}");
    if (start < 0 || end <= start) {
      throw new Error("front inbox returned non-JSON stdout");
    }
    parsed = JSON.parse(text.slice(start, end + 1)) as Record<string, unknown>;
  }
  return {
    ok: Boolean(parsed.ok),
    unread: typeof parsed.unread === "number" ? parsed.unread : 0,
    message: typeof parsed.message === "string" ? parsed.message : "",
  };
}
