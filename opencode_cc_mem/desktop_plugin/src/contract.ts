import { Schema } from "effect";
import { Ipc } from "@opencode/plugin/gui";

export const BridgeMode = Schema.Literals(["local", "wsl", "ssh"]);
export const HealthState = Schema.Literals(["up", "down", "disabled", "na"]);
export const WorkspaceMode = Schema.Literals(["front", "lane", "outside"]);
export const GoalStep = Schema.Literals(["make", "apply", "rollback"]);
export const GoalControlAction = Schema.Literals(["stop", "resume"]);
export const WorkItemApprovalKind = Schema.Literals(["talk", "change"]);
export const WorkItemControlAction = Schema.Literals(["stop", "run", "fetch"]);
export const JobStatusFilter = Schema.Literals([
  "all",
  "pending",
  "active",
  "completed",
  "ended_error",
]);

export const SubsystemHealth = Schema.Struct({
  state: HealthState,
  label: Schema.String,
  detail: Schema.String,
});

export const ProbeInput = Schema.Struct({
  serverId: Schema.optional(Schema.String),
});

export const ProbeOutput = Schema.Struct({
  ok: Schema.Boolean,
  os: Schema.String,
  mode: BridgeMode,
  sameMachine: Schema.Boolean,
  serverUrl: Schema.String,
  repoRoot: Schema.String,
  pythonBin: Schema.String,
  frontAvailable: Schema.Boolean,
  message: Schema.String,
});

export const PtyGateTestInput = Schema.Struct({
  serverId: Schema.optional(Schema.String),
});

export const PtyGateTestOutput = Schema.Struct({
  ok: Schema.Boolean,
  nonTtyBlocked: Schema.Boolean,
  ptyAllowed: Schema.Boolean,
  nonTtyExitCode: Schema.Number,
  ptyExitCode: Schema.Number,
  detail: Schema.String,
});

export const ProbeHealthInput = Schema.Struct({
  serverId: Schema.optional(Schema.String),
  sessionDirectory: Schema.optional(Schema.String),
});

export const ProbeHealthOutput = Schema.Struct({
  ok: Schema.Boolean,
  checkedAt: Schema.String,
  mode: BridgeMode,
  workspaceMode: WorkspaceMode,
  workspaceLabel: Schema.String,
  tools: SubsystemHealth,
  memory: SubsystemHealth,
  perspicacite: SubsystemHealth,
  cluster: SubsystemHealth,
  detail: Schema.String,
});

export const WatchLaneInfo = Schema.Struct({
  name: Schema.String,
  alwaysOn: Schema.Boolean,
  autoExecute: Schema.Boolean,
  loopRunning: Schema.Boolean,
  loopPid: Schema.NullOr(Schema.Number),
  goalCount: Schema.Number,
  pendingCount: Schema.Number,
});

export const WatchGoalListItem = Schema.Struct({
  goalId: Schema.String,
  phase: Schema.String,
  round: Schema.Number,
  bestScore: Schema.NullOr(Schema.Number),
  pendingStep: Schema.NullOr(Schema.String),
  stopped: Schema.Boolean,
});

export const WatchMetricInfo = Schema.Struct({
  name: Schema.String,
  direction: Schema.String,
  target: Schema.NullOr(Schema.Number),
  value: Schema.NullOr(Schema.Number),
});

export const WatchBudgetUsage = Schema.Struct({
  tokens: Schema.Number,
  costUsd: Schema.Number,
  wallMinutes: Schema.Number,
  jobs: Schema.Number,
});

export const WatchBudgetCaps = Schema.Struct({
  maxRounds: Schema.Number,
  maxTokens: Schema.Number,
  maxCostUsd: Schema.Number,
  maxWallMinutes: Schema.Number,
  maxJobs: Schema.Number,
});

export const WatchKillCounters = Schema.Struct({
  noProgressRounds: Schema.Number,
  repeatedFailures: Schema.Number,
  goalTestFailures: Schema.Number,
});

export const WatchPendingGoalApproval = Schema.Struct({
  kind: Schema.Literals(["goal"]),
  lane: Schema.String,
  goalId: Schema.String,
  round: Schema.Number,
  step: GoalStep,
  workItem: Schema.String,
  nonce: Schema.String,
  contentHash: Schema.String,
  targets: Schema.Array(Schema.String),
  verify: Schema.Array(Schema.String),
  requestSummary: Schema.String,
  patchPreview: Schema.String,
  patchTruncated: Schema.Boolean,
});

export const WatchRoundStepSummary = Schema.Struct({
  workItem: Schema.String,
  outcome: Schema.String,
  error: Schema.String,
});

export const WatchRoundRecord = Schema.Struct({
  round: Schema.Number,
  decision: Schema.String,
  kill: Schema.NullOr(Schema.String),
  goalTestExit: Schema.NullOr(Schema.Number),
  metricValue: Schema.NullOr(Schema.Number),
  make: Schema.NullOr(WatchRoundStepSummary),
  apply: Schema.NullOr(WatchRoundStepSummary),
  rollback: Schema.NullOr(WatchRoundStepSummary),
  tokens: Schema.Number,
  costUsd: Schema.Number,
  wallMinutes: Schema.Number,
  jobs: Schema.Number,
});

export const WatchKillLedgerEntry = Schema.Struct({
  rule: Schema.String,
  round: Schema.Number,
  condition: Schema.String,
  evidence: Schema.String,
});

export const WatchGoalDetail = Schema.Struct({
  goalId: Schema.String,
  goalText: Schema.String,
  phase: Schema.String,
  round: Schema.Number,
  stopped: Schema.Boolean,
  lastDecision: Schema.NullOr(Schema.String),
  bestScore: Schema.NullOr(Schema.Number),
  bestRound: Schema.NullOr(Schema.Number),
  filesAtBest: Schema.NullOr(Schema.Boolean),
  metric: Schema.NullOr(WatchMetricInfo),
  goalTestExit: Schema.NullOr(Schema.Number),
  budgetUsed: WatchBudgetUsage,
  budgetCaps: WatchBudgetCaps,
  counters: WatchKillCounters,
  killCaps: WatchKillCounters,
  pending: Schema.NullOr(WatchPendingGoalApproval),
  rounds: Schema.Array(WatchRoundRecord),
  killLedger: Schema.Array(WatchKillLedgerEntry),
  driverLogTail: Schema.String,
  testLogTail: Schema.String,
});

export const WatchJobItem = Schema.Struct({
  workItemId: Schema.String,
  kind: Schema.Literals(["change", "talk"]),
  protocol: Schema.String,
  state: Schema.String,
  outcome: Schema.String,
  createdAt: Schema.String,
  updatedAt: Schema.String,
  targets: Schema.Array(Schema.String),
  ofWorkItem: Schema.String,
  goalId: Schema.NullOr(Schema.String),
  pendingNonce: Schema.NullOr(Schema.String),
  contentHash: Schema.String,
  campaignDir: Schema.String,
  reportPath: Schema.String,
  patchPath: Schema.String,
  patchPreview: Schema.String,
  patchTruncated: Schema.Boolean,
  logTail: Schema.String,
});

export const PollWatchInput = Schema.Struct({
  serverId: Schema.optional(Schema.String),
  lane: Schema.optional(Schema.String),
  goalId: Schema.optional(Schema.String),
  statusFilter: Schema.optional(JobStatusFilter),
});

export const WatchInboxEntry = Schema.Struct({
  id: Schema.String,
  category: Schema.String,
  lane: Schema.String,
  thread: Schema.String,
  workItem: Schema.String,
  run: Schema.String,
  at: Schema.String,
  path: Schema.String,
});

export const AckFrontInboxInput = Schema.Struct({
  serverId: Schema.optional(Schema.String),
  ids: Schema.Array(Schema.String),
});

export const AckFrontInboxOutput = Schema.Struct({
  ok: Schema.Boolean,
  unread: Schema.Number,
  message: Schema.String,
});

export const PollWatchOutput = Schema.Struct({
  ok: Schema.Boolean,
  checkedAt: Schema.String,
  mode: BridgeMode,
  frontAvailable: Schema.Boolean,
  message: Schema.String,
  selectedLane: Schema.String,
  lanes: Schema.Array(WatchLaneInfo),
  goals: Schema.Array(WatchGoalListItem),
  activeGoal: Schema.NullOr(WatchGoalDetail),
  goalError: Schema.String,
  jobs: Schema.Array(WatchJobItem),
  totalJobs: Schema.Number,
  pendingCount: Schema.Number,
  inboxDigest: Schema.String,
  inboxEntries: Schema.Array(WatchInboxEntry),
});

export const ApproveGoalStepInput = Schema.Struct({
  serverId: Schema.optional(Schema.String),
  lane: Schema.String,
  goalId: Schema.String,
  round: Schema.Number,
  step: GoalStep,
  nonce: Schema.String,
});

export const RejectGoalStepInput = Schema.Struct({
  serverId: Schema.optional(Schema.String),
  lane: Schema.String,
  goalId: Schema.String,
  round: Schema.Number,
  step: Schema.optional(GoalStep),
  reason: Schema.optional(Schema.String),
});

export const ControlGoalInput = Schema.Struct({
  serverId: Schema.optional(Schema.String),
  lane: Schema.String,
  goalId: Schema.String,
  action: GoalControlAction,
});

export const ApproveWorkItemInput = Schema.Struct({
  serverId: Schema.optional(Schema.String),
  lane: Schema.String,
  kind: WorkItemApprovalKind,
  workItemId: Schema.String,
  nonce: Schema.String,
});

export const ControlWorkItemInput = Schema.Struct({
  serverId: Schema.optional(Schema.String),
  lane: Schema.String,
  workItemId: Schema.String,
  action: WorkItemControlAction,
});

export const WatchActionOutput = Schema.Struct({
  ok: Schema.Boolean,
  action: Schema.String,
  exitCode: Schema.Number,
  usedPty: Schema.Boolean,
  message: Schema.String,
  payloadJson: Schema.String,
});

export const ArtifactCategory = Schema.Literals([
  "structure",
  "image",
  "table",
  "report",
  "patch",
  "log",
  "data",
]);

export const ArtifactEncoding = Schema.Literals(["utf8", "base64"]);

export const ArtifactEntry = Schema.Struct({
  id: Schema.String,
  name: Schema.String,
  relPath: Schema.String,
  category: ArtifactCategory,
  ext: Schema.String,
  sizeBytes: Schema.Number,
  modifiedAt: Schema.String,
  source: Schema.Literals(["goal", "run", "lane"]),
  runId: Schema.String,
});

export const ListArtifactsInput = Schema.Struct({
  serverId: Schema.optional(Schema.String),
  lane: Schema.String,
  goalId: Schema.optional(Schema.String),
  workItemId: Schema.optional(Schema.String),
});

export const ListArtifactsOutput = Schema.Struct({
  ok: Schema.Boolean,
  checkedAt: Schema.String,
  lane: Schema.String,
  laneRoot: Schema.String,
  message: Schema.String,
  artifacts: Schema.Array(ArtifactEntry),
});

export const ReadArtifactInput = Schema.Struct({
  serverId: Schema.optional(Schema.String),
  lane: Schema.String,
  relPath: Schema.String,
  maxBytes: Schema.optional(Schema.Number),
});

export const ReadArtifactOutput = Schema.Struct({
  ok: Schema.Boolean,
  lane: Schema.String,
  relPath: Schema.String,
  name: Schema.String,
  ext: Schema.String,
  category: ArtifactCategory,
  mime: Schema.String,
  encoding: ArtifactEncoding,
  content: Schema.String,
  sizeBytes: Schema.Number,
  truncated: Schema.Boolean,
  message: Schema.String,
});

export const LoadViewerAssetInput = Schema.Struct({
  asset: Schema.Literals(["3dmol"]),
});

export const LoadViewerAssetOutput = Schema.Struct({
  ok: Schema.Boolean,
  asset: Schema.String,
  script: Schema.String,
  message: Schema.String,
});

export const MemoryTier = Schema.Literals(["entries", "staging", "skills"]);

export const StagingEntryAction = Schema.Literals([
  "confirm",
  "confirm_acknowledge",
  "park",
  "unpark",
  "reject",
]);

// P0: delivery group and origin for the Knowledge tier. The wire tier value
// stays "skills"; these two fields say how a row is delivered and who owns it.
export const NotebookGroup = Schema.Literals(["always-on", "on-demand", "adopted", "memory"]);
export const NotebookOrigin = Schema.Literals(["repo", "project", "user", "hub"]);

export const CollegiumObservePage = Schema.Literals([
  "index",
  "mine",
  "library",
  "inbox",
  "health",
]);

export const NotebookCounts = Schema.Struct({
  entries: Schema.Number,
  staging: Schema.Number,
  parked: Schema.Number,
  skills: Schema.Number,
});

export const NotebookEntrySummary = Schema.Struct({
  id: Schema.String,
  name: Schema.String,
  tier: MemoryTier,
  title: Schema.String,
  entryType: Schema.String,
  description: Schema.String,
  confidence: Schema.Number,
  observationCount: Schema.Number,
  source: Schema.String,
  created: Schema.String,
  updated: Schema.String,
  parked: Schema.Boolean,
  tags: Schema.Array(Schema.String),
  tools: Schema.Array(Schema.String),
  relPath: Schema.String,
  group: NotebookGroup,
  origin: NotebookOrigin,
});

export const ListNotebookInput = Schema.Struct({
  serverId: Schema.optional(Schema.String),
  lane: Schema.optional(Schema.String),
  tier: Schema.optional(MemoryTier),
  query: Schema.optional(Schema.String),
});

export const ListNotebookOutput = Schema.Struct({
  ok: Schema.Boolean,
  checkedAt: Schema.String,
  lane: Schema.String,
  projectDir: Schema.String,
  magnoliaDir: Schema.String,
  tier: MemoryTier,
  counts: NotebookCounts,
  entries: Schema.Array(NotebookEntrySummary),
  message: Schema.String,
});

export const ReadNotebookEntryInput = Schema.Struct({
  serverId: Schema.optional(Schema.String),
  lane: Schema.optional(Schema.String),
  tier: MemoryTier,
  entryId: Schema.String,
});

export const ReadNotebookEntryOutput = Schema.Struct({
  ok: Schema.Boolean,
  lane: Schema.String,
  tier: MemoryTier,
  id: Schema.String,
  name: Schema.String,
  title: Schema.String,
  entryType: Schema.String,
  description: Schema.String,
  confidence: Schema.Number,
  observationCount: Schema.Number,
  source: Schema.String,
  created: Schema.String,
  updated: Schema.String,
  lastVerified: Schema.String,
  parked: Schema.Boolean,
  tags: Schema.Array(Schema.String),
  tools: Schema.Array(Schema.String),
  sessions: Schema.Array(Schema.String),
  frontmatterJson: Schema.String,
  bodyMarkdown: Schema.String,
  rawMarkdown: Schema.String,
  relPath: Schema.String,
  message: Schema.String,
});

export const ActStagingEntryInput = Schema.Struct({
  serverId: Schema.optional(Schema.String),
  lane: Schema.optional(Schema.String),
  entryId: Schema.String,
  action: StagingEntryAction,
});

export const ConflictCandidatePair = Schema.Struct({
  bFilename: Schema.String,
  bTier: Schema.String,
  diffs: Schema.Array(Schema.String),
});

export const ActStagingEntryOutput = Schema.Struct({
  ok: Schema.Boolean,
  status: Schema.String,
  action: StagingEntryAction,
  entryId: Schema.String,
  destPath: Schema.String,
  message: Schema.String,
  conflictCandidates: Schema.Array(ConflictCandidatePair),
});

export const CollegiumDraft = Schema.Struct({
  draftId: Schema.String,
  project: Schema.String,
  lesson: Schema.String,
  source: Schema.String,
  createdAt: Schema.String,
});

export const GetCollegiumStatusInput = Schema.Struct({
  serverId: Schema.optional(Schema.String),
  profile: Schema.optional(Schema.String),
});

export const GetCollegiumStatusOutput = Schema.Struct({
  ok: Schema.Boolean,
  available: Schema.Boolean,
  configured: Schema.Boolean,
  profile: Schema.String,
  profiles: Schema.Array(Schema.String),
  memberId: Schema.String,
  serverUrl: Schema.String,
  message: Schema.String,
  drafts: Schema.Array(CollegiumDraft),
});

export const OpenCollegiumObserveInput = Schema.Struct({
  serverId: Schema.optional(Schema.String),
  profile: Schema.optional(Schema.String),
  page: CollegiumObservePage,
});

export const OpenCollegiumObserveOutput = Schema.Struct({
  ok: Schema.Boolean,
  url: Schema.String,
  page: CollegiumObservePage,
  memberId: Schema.String,
  message: Schema.String,
});

export const PreviewCollegiumDraftInput = Schema.Struct({
  serverId: Schema.optional(Schema.String),
  profile: Schema.optional(Schema.String),
  draftId: Schema.String,
});

export const PreviewCollegiumDraftOutput = Schema.Struct({
  ok: Schema.Boolean,
  draftId: Schema.String,
  project: Schema.String,
  lesson: Schema.String,
  excerpt: Schema.String,
  command: Schema.String,
  message: Schema.String,
});

// Settings view: the model side file (llm-setup.json). The host reads and
// writes it through the bridge; the renderer never touches the file.
export const ModelSettings = Schema.Struct({
  mainModel: Schema.String,
  memoryModel: Schema.String,
  memoryProvider: Schema.String,
  memoryEnabled: Schema.Boolean,
  path: Schema.String,
});

export const GetModelSettingsInput = Schema.Struct({
  serverId: Schema.optional(Schema.String),
});

export const GetModelSettingsOutput = Schema.Struct({
  ok: Schema.Boolean,
  settings: ModelSettings,
  message: Schema.String,
});

export const SetModelSettingsInput = Schema.Struct({
  serverId: Schema.optional(Schema.String),
  mainModel: Schema.optional(Schema.String),
  memoryModel: Schema.optional(Schema.String),
  memoryProvider: Schema.optional(Schema.String),
  verify: Schema.Boolean,
});

export const SetModelSettingsOutput = Schema.Struct({
  ok: Schema.Boolean,
  verified: Schema.Boolean,
  settings: ModelSettings,
  message: Schema.String,
});

export const VerifyModelSettingInput = Schema.Struct({
  serverId: Schema.optional(Schema.String),
  model: Schema.String,
  provider: Schema.optional(Schema.String),
});

export const VerifyModelSettingOutput = Schema.Struct({
  ok: Schema.Boolean,
  message: Schema.String,
});

// D2/D3 keep the action surface narrow and typed per Safety Property G1:
// only explicit human approval methods use the PTY wrapper (`requirePty: true`),
// artifact reads stay strictly confined to the resolved lane directory,
// and no generic caller-controlled CLI runner is exposed.
export const PollMolViewInput = Schema.Struct({
  serverId: Schema.optional(Schema.String),
});

// Command payloads are opaque at the IPC boundary; the renderer validates each
// one with validateMolViewCommand (mol_view.ts) before applying it.
export const PollMolViewOutput = Schema.Struct({
  commands: Schema.Array(Schema.Unknown),
});

export const MagnoliaBridgeIpc = Ipc.define({
  id: "magnolia.desktop.bridge",
  methods: {
    pollMolViewCommands: {
      input: PollMolViewInput,
      output: PollMolViewOutput,
    },
    probeEnvironment: {
      input: ProbeInput,
      output: ProbeOutput,
    },
    runPtyGateSelfTest: {
      input: PtyGateTestInput,
      output: PtyGateTestOutput,
    },
    probeHealth: {
      input: ProbeHealthInput,
      output: ProbeHealthOutput,
    },
    pollWatch: {
      input: PollWatchInput,
      output: PollWatchOutput,
    },
    ackFrontInbox: {
      input: AckFrontInboxInput,
      output: AckFrontInboxOutput,
    },
    approveGoalStep: {
      input: ApproveGoalStepInput,
      output: WatchActionOutput,
    },
    rejectGoalStep: {
      input: RejectGoalStepInput,
      output: WatchActionOutput,
    },
    controlGoal: {
      input: ControlGoalInput,
      output: WatchActionOutput,
    },
    approveWorkItem: {
      input: ApproveWorkItemInput,
      output: WatchActionOutput,
    },
    controlWorkItem: {
      input: ControlWorkItemInput,
      output: WatchActionOutput,
    },
    listArtifacts: {
      input: ListArtifactsInput,
      output: ListArtifactsOutput,
    },
    readArtifact: {
      input: ReadArtifactInput,
      output: ReadArtifactOutput,
    },
    loadViewerAsset: {
      input: LoadViewerAssetInput,
      output: LoadViewerAssetOutput,
    },
    listNotebook: {
      input: ListNotebookInput,
      output: ListNotebookOutput,
    },
    readNotebookEntry: {
      input: ReadNotebookEntryInput,
      output: ReadNotebookEntryOutput,
    },
    actStagingEntry: {
      input: ActStagingEntryInput,
      output: ActStagingEntryOutput,
    },
    getCollegiumStatus: {
      input: GetCollegiumStatusInput,
      output: GetCollegiumStatusOutput,
    },
    openCollegiumObserve: {
      input: OpenCollegiumObserveInput,
      output: OpenCollegiumObserveOutput,
    },
    previewCollegiumDraft: {
      input: PreviewCollegiumDraftInput,
      output: PreviewCollegiumDraftOutput,
    },
    getModelSettings: {
      input: GetModelSettingsInput,
      output: GetModelSettingsOutput,
    },
    setModelSettings: {
      input: SetModelSettingsInput,
      output: SetModelSettingsOutput,
    },
    verifyModelSetting: {
      input: VerifyModelSettingInput,
      output: VerifyModelSettingOutput,
    },
  },
});
