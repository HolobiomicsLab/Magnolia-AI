import { createEffect, createMemo, createSignal, For, onCleanup, Show, untrack } from "solid-js";
import {
  buildSandboxedMolHtml,
  inferMolFormat,
  isStructureArtifact,
  parseDelimitedTable,
  type ArtifactCategory,
  type ArtifactEntry,
  type ListArtifactsResult,
  type MolColorScheme,
  type MolStyleMode,
  type ReadArtifactResult,
} from "./artifacts.js";
import type { HealthProbeResult, WorkspaceMode } from "./health.js";
import {
  artifactInsertText,
  buildArtifactChatNote,
  type ArtifactChatInfo,
  type ArtifactChatNote,
} from "./chat_context.js";
import {
  applyMolViewerCommand,
  applyMolViewerEvent,
  atomRefName,
  emptyMolViewerState,
  measurementLabel,
  molEventChatText,
  validateMolViewCommand,
  validateMolViewEvent,
  vicinityLabel,
  type MolViewCommand,
  type MolViewEvent,
  type MolViewerState,
} from "./mol_view.js";
import type {
  ActStagingEntryResult,
  CollegiumObservePage,
  GetCollegiumStatusResult,
  ListNotebookResult,
  MemoryTier,
  NotebookEntrySummary,
  OpenCollegiumObserveResult,
  PreviewCollegiumDraftResult,
  ReadNotebookEntryResult,
  StagingEntryAction,
} from "./notebook.js";
import type {
  GetModelSettingsResult,
  SetModelSettingsResult,
  VerifyModelSettingResult,
} from "./settings.js";
import type {
  JobStatusFilter,
  PollWatchResult,
  WatchActionResult,
  WatchGoalDetail,
  WatchGoalListItem,
  WatchJobItem,
  WatchLaneInfo,
  WatchPendingGoalApproval,
} from "./watch.js";
import { resolveSessionScope } from "./watch.js";

const WATCH_POLL_MS = 5_000;

export interface WatchBridgeClient {
  probeEnvironment(
    input: { readonly serverId?: string },
    options?: { readonly signal?: AbortSignal },
  ): Promise<{
    readonly ok: boolean;
    readonly os: string;
    readonly mode: string;
    readonly sameMachine: boolean;
    readonly frontAvailable: boolean;
    readonly message: string;
  }>;
  runPtyGateSelfTest(
    input: { readonly serverId?: string },
    options?: { readonly signal?: AbortSignal },
  ): Promise<{
    readonly ok: boolean;
    readonly detail: string;
  }>;
  pollWatch(
    input: {
      readonly serverId?: string;
      readonly lane?: string;
      readonly goalId?: string;
      readonly statusFilter?: JobStatusFilter;
    },
    options?: { readonly signal?: AbortSignal },
  ): Promise<PollWatchResult>;
  approveGoalStep(
    input: {
      readonly serverId?: string;
      readonly lane: string;
      readonly goalId: string;
      readonly round: number;
      readonly step: "make" | "apply" | "rollback";
      readonly nonce: string;
    },
    options?: { readonly signal?: AbortSignal },
  ): Promise<WatchActionResult>;
  rejectGoalStep(
    input: {
      readonly serverId?: string;
      readonly lane: string;
      readonly goalId: string;
      readonly round: number;
      readonly step?: "make" | "apply" | "rollback";
      readonly reason?: string;
    },
    options?: { readonly signal?: AbortSignal },
  ): Promise<WatchActionResult>;
  controlGoal(
    input: {
      readonly serverId?: string;
      readonly lane: string;
      readonly goalId: string;
      readonly action: "stop" | "resume";
    },
    options?: { readonly signal?: AbortSignal },
  ): Promise<WatchActionResult>;
  approveWorkItem(
    input: {
      readonly serverId?: string;
      readonly lane: string;
      readonly kind: "talk" | "change";
      readonly workItemId: string;
      readonly nonce: string;
    },
    options?: { readonly signal?: AbortSignal },
  ): Promise<WatchActionResult>;
  controlWorkItem(
    input: {
      readonly serverId?: string;
      readonly lane: string;
      readonly workItemId: string;
      readonly action: "stop" | "run" | "fetch";
    },
    options?: { readonly signal?: AbortSignal },
  ): Promise<WatchActionResult>;
  listArtifacts(
    input: {
      readonly serverId?: string;
      readonly lane: string;
      readonly goalId?: string;
      readonly workItemId?: string;
    },
    options?: { readonly signal?: AbortSignal },
  ): Promise<ListArtifactsResult>;
  readArtifact(
    input: {
      readonly serverId?: string;
      readonly lane: string;
      readonly relPath: string;
      readonly maxBytes?: number;
    },
    options?: { readonly signal?: AbortSignal },
  ): Promise<ReadArtifactResult>;
  loadViewerAsset(
    input: { readonly asset: "3dmol" },
    options?: { readonly signal?: AbortSignal },
  ): Promise<{
    readonly ok: boolean;
    readonly asset: string;
    readonly script: string;
    readonly message: string;
  }>;
  pollMolViewCommands(
    input: { readonly serverId?: string },
    options?: { readonly signal?: AbortSignal },
  ): Promise<{ readonly commands: readonly unknown[] }>;
  ackFrontInbox(
    input: { readonly serverId?: string; readonly ids: readonly string[] },
    options?: { readonly signal?: AbortSignal },
  ): Promise<{ readonly ok: boolean; readonly unread: number; readonly message: string }>;
  listNotebook(
    input: {
      readonly serverId?: string;
      readonly lane?: string;
      readonly tier?: MemoryTier;
      readonly query?: string;
    },
    options?: { readonly signal?: AbortSignal },
  ): Promise<ListNotebookResult>;
  readNotebookEntry(
    input: {
      readonly serverId?: string;
      readonly lane?: string;
      readonly tier: MemoryTier;
      readonly entryId: string;
    },
    options?: { readonly signal?: AbortSignal },
  ): Promise<ReadNotebookEntryResult>;
  actStagingEntry(
    input: {
      readonly serverId?: string;
      readonly lane?: string;
      readonly entryId: string;
      readonly action: StagingEntryAction;
    },
    options?: { readonly signal?: AbortSignal },
  ): Promise<ActStagingEntryResult>;
  getCollegiumStatus(
    input: { readonly serverId?: string; readonly profile?: string },
    options?: { readonly signal?: AbortSignal },
  ): Promise<GetCollegiumStatusResult>;
  openCollegiumObserve(
    input: {
      readonly serverId?: string;
      readonly profile?: string;
      readonly page: CollegiumObservePage;
    },
    options?: { readonly signal?: AbortSignal },
  ): Promise<OpenCollegiumObserveResult>;
  previewCollegiumDraft(
    input: {
      readonly serverId?: string;
      readonly profile?: string;
      readonly draftId: string;
    },
    options?: { readonly signal?: AbortSignal },
  ): Promise<PreviewCollegiumDraftResult>;
  getModelSettings(
    input: { readonly serverId?: string },
    options?: { readonly signal?: AbortSignal },
  ): Promise<GetModelSettingsResult>;
  setModelSettings(
    input: {
      readonly serverId?: string;
      readonly mainModel?: string;
      readonly memoryModel?: string;
      readonly memoryProvider?: string;
      readonly verify: boolean;
    },
    options?: { readonly signal?: AbortSignal },
  ): Promise<SetModelSettingsResult>;
  verifyModelSetting(
    input: {
      readonly serverId?: string;
      readonly model: string;
      readonly provider?: string;
    },
    options?: { readonly signal?: AbortSignal },
  ): Promise<VerifyModelSettingResult>;
}

export interface WatchPanelProps {
  readonly ui: {
    readonly Button: any;
    readonly Markdown?: any;
  };
  readonly t: (key: string) => string;
  readonly rootSignal: AbortSignal;
  readonly bridge: WatchBridgeClient;
  readonly serverId: string;
  readonly serverName: string;
  /** Stable per-session key (`MountedSession.key`). Use it for per-project state. */
  readonly sessionKey: string;
  readonly sessionDirectory: string;
  /** Magnolia project resolved from the session directory; "" when outside. */
  readonly project: () => string;
  readonly workspace: () => { readonly workspaceMode: WorkspaceMode; readonly workspaceLabel: string; readonly project: string };
  readonly modeBadgeStyle: (mode: WorkspaceMode) => Record<string, string | number>;
  readonly health: () => HealthProbeResult | null;
  readonly refreshingHealth: () => boolean;
  readonly onRefreshHealth: () => void;
  readonly openExternalUrl?: (url: string) => void;
  readonly copyText?: (text: string) => void;
  readonly insertChatText?: (text: string) => void;
  /** Attaches a context chip to the chat composer (host shows feedback). */
  readonly attachChatNote?: (note: ArtifactChatNote) => void;
  /** Toggles OpenCode Desktop's own terminal pane (host shows feedback). */
  readonly openTerminal?: () => void;
  /** Display text of the terminal keybind, e.g. "Ctrl+T"; "" when unbound. */
  readonly terminalKeybind?: () => string;
  /** Plugin id used as the origin of attached chat notes. */
  readonly chatOrigin?: string;
  readonly combineSignals: (
    a?: AbortSignal,
    b?: AbortSignal,
  ) => { readonly signal: AbortSignal; cleanup(): void };
  /** Window-lifetime per-artifact viewer state (D6 follow-up). */
  readonly molViewerStates?: Map<string, MolViewerState>;
  /** Window-lifetime active tab/artifact per session (survives unmounts). */
  readonly molViewerActive?: Map<
    string,
    {
      readonly viewTab: WatchViewTab;
      readonly artifactLane: string;
      readonly selectedArtifactPath: string;
    }
  >;
}

export type WatchViewTab = "watch" | "jobs" | "artifacts" | "notebook" | "diagnostics" | "settings";

const GUI_BUILD = "2026-12-08-d6-r7";

const cardStyle: Record<string, string | number> = {
  padding: "9px 10px",
  "border-radius": "6px",
  border: "1px solid var(--border-weak-base, rgba(128,128,128,0.28))",
  background: "var(--surface-raised-base, rgba(128,128,128,0.04))",
  display: "flex",
  "flex-direction": "column",
  gap: "6px",
};

const monoPreStyle: Record<string, string | number> = {
  "font-size": "11px",
  "line-height": "1.35",
  "white-space": "pre-wrap",
  "word-break": "break-word",
  "max-height": "190px",
  overflow: "auto",
  margin: 0,
  padding: "7px",
  "border-radius": "4px",
  background: "rgba(0,0,0,0.14)",
  border: "1px solid var(--border-weak-base, rgba(128,128,128,0.22))",
};

function isTerminalPhase(phase: string): boolean {
  return phase === "completed" || phase === "stopped" || phase === "killed";
}

function phaseBadgeStyle(phase: string): Record<string, string | number> {
  let color = "#2563eb";
  let bg = "rgba(37, 99, 235, 0.12)";
  let border = "rgba(37, 99, 235, 0.38)";
  if (phase === "completed") {
    color = "#16a34a";
    bg = "rgba(22, 163, 74, 0.12)";
    border = "rgba(22, 163, 74, 0.38)";
  } else if (phase.startsWith("waiting_") || phase === "candidate" || phase === "pending" || phase === "queued") {
    color = "#d97706";
    bg = "rgba(217, 119, 6, 0.12)";
    border = "rgba(217, 119, 6, 0.42)";
  } else if (phase === "stopped" || phase === "killed" || phase === "failed") {
    color = "#dc2626";
    bg = "rgba(220, 38, 38, 0.12)";
    border = "rgba(220, 38, 38, 0.40)";
  }
  return {
    display: "inline-flex",
    "align-items": "center",
    padding: "1px 7px",
    "border-radius": "9999px",
    "font-size": "10.5px",
    "font-weight": 600,
    color,
    background: bg,
    border: `1px solid ${border}`,
    "white-space": "nowrap",
  };
}

function BudgetBar(props: {
  readonly label: string;
  readonly used: number;
  readonly cap: number;
  readonly formatted: string;
}) {
  const pct = () => {
    if (props.cap <= 0) return 0;
    return Math.max(0, Math.min(100, (props.used / props.cap) * 100));
  };
  const barColor = () => {
    const p = pct();
    if (p >= 95) return "#dc2626";
    if (p >= 80) return "#d97706";
    return "#16a34a";
  };
  return (
    <div style={{ display: "flex", "flex-direction": "column", gap: "2px", "font-size": "11px" }}>
      <div style={{ display: "flex", "justify-content": "space-between", opacity: 0.9 }}>
        <span>{props.label}</span>
        <span style={{ "font-family": "monospace" }}>{props.formatted}</span>
      </div>
      <div
        style={{
          height: "5px",
          "border-radius": "9999px",
          background: "rgba(128,128,128,0.22)",
          overflow: "hidden",
        }}
      >
        <div
          style={{
            width: `${pct().toFixed(1)}%`,
            height: "100%",
            background: barColor(),
          }}
        />
      </div>
    </div>
  );
}

function RefreshIconButton(props: {
  readonly ui: WatchPanelProps["ui"];
  readonly title: string;
  readonly spinning: boolean;
  readonly onClick: () => void;
}) {
  let svgEl: SVGSVGElement | undefined;
  let anim: Animation | null = null;

  createEffect(() => {
    const active = props.spinning;
    if (!svgEl || typeof svgEl.animate !== "function") return;
    if (active) {
      if (!anim) {
        anim = svgEl.animate(
          [{ transform: "rotate(0deg)" }, { transform: "rotate(360deg)" }],
          { duration: 750, iterations: Infinity, easing: "linear" },
        );
      }
    } else if (anim) {
      anim.cancel();
      anim = null;
    }
  });

  onCleanup(() => {
    if (anim) {
      anim.cancel();
      anim = null;
    }
  });

  return (
    <props.ui.Button
      size="small"
      variant="ghost"
      aria-label={props.title}
      title={props.title}
      onClick={props.onClick}
      style={{
        "min-width": "26px",
        padding: "0 5px",
      }}
    >
      <svg
        ref={(el) => {
          svgEl = el;
        }}
        width="13"
        height="13"
        viewBox="0 0 16 16"
        fill="none"
        stroke="currentColor"
        stroke-width="1.6"
        stroke-linecap="round"
        stroke-linejoin="round"
        aria-hidden="true"
        style={{ display: "block", "transform-origin": "50% 50%" }}
      >
        <path d="M13 8a5 5 0 1 1-1-3" />
        <path d="M12 2.3V5H9.3" />
      </svg>
    </props.ui.Button>
  );
}

export function WatchPanel(props: WatchPanelProps) {
  const initialProject = props.project();
  const savedActive = props.molViewerActive?.get(props.sessionKey);
  const [viewTab, setViewTab] = createSignal<WatchViewTab>(savedActive?.viewTab ?? "watch");
  const [selectedLane, setSelectedLane] = createSignal<string>(initialProject);
  const [selectedGoalId, setSelectedGoalId] = createSignal<string>("");
  const [statusFilter, setStatusFilter] = createSignal<JobStatusFilter>("all");
  const [autoPoll, setAutoPoll] = createSignal(true);

  const [snapshot, setSnapshot] = createSignal<PollWatchResult | null>(null);
  const [pollingWatch, setPollingWatch] = createSignal(false);
  const [watchError, setWatchError] = createSignal("");

  const [actionBusy, setActionBusy] = createSignal(false);
  const [actionNotice, setActionNotice] = createSignal<{ readonly ok: boolean; readonly text: string } | null>(null);
  const [rejectReason, setRejectReason] = createSignal("");
  const [logSource, setLogSource] = createSignal<"driver" | "test">("driver");
  const [fetchedDetail, setFetchedDetail] = createSignal<{ readonly workItemId: string; readonly json: string } | null>(null);

  const [probe, setProbe] = createSignal<string>("Not probed yet");
  const [gate, setGate] = createSignal<string>("Not tested yet");
  const [probing, setProbing] = createSignal(false);
  const [testing, setTesting] = createSignal(false);

  const [artifactLane, setArtifactLane] = createSignal(savedActive?.artifactLane ?? initialProject);
  const [artifactsList, setArtifactsList] = createSignal<ListArtifactsResult | null>(null);
  const [artifactsLoading, setArtifactsLoading] = createSignal(false);
  const [artifactsError, setArtifactsError] = createSignal("");
  const [artifactCategory, setArtifactCategory] = createSignal<"all" | ArtifactCategory>("all");
  const [artifactQuery, setArtifactQuery] = createSignal("");
  const [artifactWorkItem, setArtifactWorkItem] = createSignal("");
  const [selectedArtifactPath, setSelectedArtifactPath] = createSignal(
    savedActive?.selectedArtifactPath ?? "",
  );
  const [artifactContent, setArtifactContent] = createSignal<ReadArtifactResult | null>(null);
  const [artifactReading, setArtifactReading] = createSignal(false);
  const [molScript, setMolScript] = createSignal("");
  const [molScriptError, setMolScriptError] = createSignal("");
  const selectedArtifactKey = (): string =>
    `${props.sessionKey}\n${artifactLane()}\n${selectedArtifactPath()}`;
  const savedViewerState = (): MolViewerState | undefined =>
    selectedArtifactPath() ? props.molViewerStates?.get(selectedArtifactKey()) : undefined;
  const initialViewerState = savedViewerState();
  const [molStyle, setMolStyle] = createSignal<MolStyleMode>(
    initialViewerState?.styleMode ?? "cartoon",
  );
  const [molColor, setMolColor] = createSignal<MolColorScheme>(
    initialViewerState?.colorScheme ?? "chain",
  );
  const [showRawArtifact, setShowRawArtifact] = createSignal(false);
  const [artifactListHeight, setArtifactListHeight] = createSignal(170);
  const [artifactListCollapsed, setArtifactListCollapsed] = createSignal(false);
  const [artifactViewerHeight, setArtifactViewerHeight] = createSignal(360);
  const [draggingResize, setDraggingResize] = createSignal(false);
  let activeDragCleanup: (() => void) | null = null;

  const [notebookLane, setNotebookLane] = createSignal(initialProject);
  const [notebookTier, setNotebookTier] = createSignal<MemoryTier>("staging");
  // P0: group filter for the Knowledge tier. "all" shows every delivery group.
  const [notebookGroupFilter, setNotebookGroupFilter] = createSignal("all");
  const [notebookQuery, setNotebookQuery] = createSignal("");
  const [notebookList, setNotebookList] = createSignal<ListNotebookResult | null>(null);
  const [notebookLoading, setNotebookLoading] = createSignal(false);
  const [notebookError, setNotebookError] = createSignal("");
  const [selectedNotebookId, setSelectedNotebookId] = createSignal("");
  const [notebookDetail, setNotebookDetail] = createSignal<ReadNotebookEntryResult | null>(null);
  const [notebookRaw, setNotebookRaw] = createSignal(false);
  const [notebookListHeight, setNotebookListHeight] = createSignal(180);
  const [notebookListCollapsed, setNotebookListCollapsed] = createSignal(false);
  const [notebookDetailHeight, setNotebookDetailHeight] = createSignal(340);
  const [stagingBusy, setStagingBusy] = createSignal(false);
  const [stagingNotice, setStagingNotice] = createSignal<ActStagingEntryResult | null>(null);

  // Settings tab: model choices from <repo>/opencode_cc_mem/.magnolia/llm-setup.json.
  const [modelSettings, setModelSettings] = createSignal<GetModelSettingsResult | null>(null);
  const [settingsMain, setSettingsMain] = createSignal("");
  const [settingsMemory, setSettingsMemory] = createSignal("");
  const [settingsProvider, setSettingsProvider] = createSignal("");
  const [settingsBusy, setSettingsBusy] = createSignal(false);
  const [settingsNotice, setSettingsNotice] = createSignal<{ readonly ok: boolean; readonly text: string } | null>(null);

  const [collegiumStatus, setCollegiumStatus] = createSignal<GetCollegiumStatusResult | null>(null);
  const [collegiumProfile, setCollegiumProfile] = createSignal("");
  const [collegiumBusy, setCollegiumBusy] = createSignal(false);
  const [collegiumNotice, setCollegiumNotice] = createSignal<{ readonly ok: boolean; readonly text: string } | null>(null);
  const [previewDraft, setPreviewDraft] = createSignal<PreviewCollegiumDraftResult | null>(null);
  const [ackingInboxId, setAckingInboxId] = createSignal("");
  const [inboxNotice, setInboxNotice] = createSignal("");

  const pollInFlight = new Set<AbortController>();
  const actionInFlight = new Set<AbortController>();
  const probeInFlight = new Set<AbortController>();
  const gateInFlight = new Set<AbortController>();
  const stagingInFlight = new Set<AbortController>();
  const collegiumStatusInFlight = new Set<AbortController>();
  const collegiumActionInFlight = new Set<AbortController>();
  const artifactListInFlight = new Set<AbortController>();
  const artifactReadInFlight = new Set<AbortController>();
  const notebookListInFlight = new Set<AbortController>();
  const notebookReadInFlight = new Set<AbortController>();
  let watchSeq = 0;
  let artifactListSeq = 0;
  let artifactReadSeq = 0;
  let notebookListSeq = 0;
  let notebookReadSeq = 0;
  let collegiumStatusSeq = 0;
  let notebookSearchTimer: ReturnType<typeof setTimeout> | null = null;

  const abortControllers = (set: Set<AbortController>) => {
    for (const controller of set) {
      controller.abort();
    }
    set.clear();
  };

  const clearNotebookSearchTimer = () => {
    if (notebookSearchTimer !== null) {
      clearTimeout(notebookSearchTimer);
      notebookSearchTimer = null;
    }
  };

  const abortPolls = () => abortControllers(pollInFlight);

  const abortArtifactsInFlight = () => {
    abortControllers(artifactListInFlight);
    abortControllers(artifactReadInFlight);
  };

  const abortNotebookInFlight = () => {
    clearNotebookSearchTimer();
    abortControllers(notebookListInFlight);
    abortControllers(notebookReadInFlight);
  };

  const abortAllInFlight = () => {
    abortPolls();
    abortControllers(actionInFlight);
    abortControllers(probeInFlight);
    abortControllers(gateInFlight);
    abortControllers(stagingInFlight);
    abortControllers(collegiumStatusInFlight);
    abortControllers(collegiumActionInFlight);
    abortArtifactsInFlight();
    abortNotebookInFlight();
  };

  const formatBytes = (n: number): string => {
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
    return `${(n / (1024 * 1024)).toFixed(2)} MB`;
  };

  const ensureMolScriptLoaded = async (signal: AbortSignal): Promise<string> => {
    if (molScript()) return molScript();
    if (typeof props.bridge.loadViewerAsset !== "function") {
      setMolScriptError("Viewer asset loader unavailable");
      return "";
    }
    try {
      const res = await props.bridge.loadViewerAsset({ asset: "3dmol" }, { signal });
      if (!res.ok || !res.script) {
        setMolScriptError(res.message || "Failed to load bundled 3Dmol.js");
        return "";
      }
      setMolScriptError("");
      setMolScript(res.script);
      return res.script;
    } catch (err) {
      if (!signal.aborted) {
        setMolScriptError(err instanceof Error ? err.message : String(err));
      }
      return "";
    }
  };

  const openArtifact = async (entry: ArtifactEntry, laneOverride?: string) => {
    const lane = laneOverride ?? artifactsList()?.lane ?? artifactLane();
    if (!lane || typeof props.bridge.readArtifact !== "function") return;
    abortControllers(artifactReadInFlight);
    const mySeq = ++artifactReadSeq;
    const serverId = props.serverId;
    const sessionKey = props.sessionKey;
    const controller = new AbortController();
    artifactReadInFlight.add(controller);
    const combined = props.combineSignals(controller.signal, props.rootSignal);
    setSelectedArtifactPath(entry.relPath);
    setShowRawArtifact(false);
    setArtifactReading(true);

    try {
      const [doc] = await Promise.all([
        props.bridge.readArtifact(
          { serverId, lane, relPath: entry.relPath },
          { signal: combined.signal },
        ),
        isStructureArtifact(entry.ext, entry.category)
          ? ensureMolScriptLoaded(combined.signal)
          : Promise.resolve(""),
      ]);
      if (!isCurrentRun(controller, sessionKey) || mySeq !== artifactReadSeq) return;
      setArtifactContent(doc);
    } catch (err) {
      if (isCurrentRun(controller, sessionKey) && mySeq === artifactReadSeq) {
        setArtifactContent({
          ok: false,
          lane,
          relPath: entry.relPath,
          name: entry.name,
          ext: entry.ext,
          category: entry.category,
          mime: "text/plain",
          encoding: "utf8",
          content: "",
          sizeBytes: entry.sizeBytes,
          truncated: false,
          message: err instanceof Error ? err.message : String(err),
        });
      }
    } finally {
      combined.cleanup();
      artifactReadInFlight.delete(controller);
      if (!props.rootSignal.aborted && props.sessionKey === sessionKey) {
        setArtifactReading(artifactReadInFlight.size > 0);
      }
    }
  };

  const refreshArtifacts = async (opts: { readonly lane?: string; readonly workItemId?: string; readonly force?: boolean } = {}) => {
    const lane = opts.lane ?? artifactLane();
    if (!lane || typeof props.bridge.listArtifacts !== "function") return;
    if (!opts.force && artifactListInFlight.size > 0) return;
    if (opts.force) {
      abortControllers(artifactListInFlight);
    }
    const mySeq = ++artifactListSeq;
    const serverId = props.serverId;
    const sessionKey = props.sessionKey;
    const controller = new AbortController();
    artifactListInFlight.add(controller);
    const combined = props.combineSignals(controller.signal, props.rootSignal);
    setArtifactsLoading(true);
    setArtifactsError("");
    try {
      // Only use the snapshot's active goal when the snapshot belongs to this
      // project; after a project override it still holds the old project.
      const snapshotGoalId = snap()?.selectedLane === lane ? snap()?.activeGoal?.goalId : undefined;
      const res = await props.bridge.listArtifacts(
        {
          serverId,
          lane,
          goalId: selectedGoalId() || snapshotGoalId || undefined,
          workItemId: (opts.workItemId ?? artifactWorkItem()) || undefined,
        },
        { signal: combined.signal },
      );
      if (!isCurrentRun(controller, sessionKey) || mySeq !== artifactListSeq) return;
      setArtifactsList(res);
      if (!res.ok) {
        setArtifactsError(res.message || "Failed to list artifacts");
      }
      const curPath = selectedArtifactPath();
      const stillExists = res.artifacts.find((a) => a.relPath === curPath);
      if (stillExists) {
        if (!artifactContent() || artifactContent()!.relPath !== stillExists.relPath || artifactContent()!.lane !== lane) {
          void openArtifact(stillExists, lane);
        }
      } else if (res.artifacts.length > 0) {
        const preferred =
          res.artifacts.find((a) => a.category === "structure") ||
          res.artifacts.find((a) => a.category === "report" || a.category === "image") ||
          res.artifacts[0];
        void openArtifact(preferred, lane);
      } else {
        abortControllers(artifactReadInFlight);
        artifactReadSeq += 1;
        setSelectedArtifactPath("");
        setArtifactContent(null);
        setArtifactReading(false);
      }
    } catch (err) {
      if (isCurrentRun(controller, sessionKey) && mySeq === artifactListSeq) {
        setArtifactsError(err instanceof Error ? err.message : String(err));
      }
    } finally {
      combined.cleanup();
      artifactListInFlight.delete(controller);
      if (!props.rootSignal.aborted && props.sessionKey === sessionKey) {
        setArtifactsLoading(artifactListInFlight.size > 0);
      }
    }
  };

  const openNotebookEntry = async (entry: NotebookEntrySummary) => {
    if (!notebookLane() || typeof props.bridge.readNotebookEntry !== "function") return;
    abortControllers(notebookReadInFlight);
    const mySeq = ++notebookReadSeq;
    const serverId = props.serverId;
    const sessionKey = props.sessionKey;
    const controller = new AbortController();
    notebookReadInFlight.add(controller);
    const combined = props.combineSignals(controller.signal, props.rootSignal);
    setSelectedNotebookId(entry.id);
    setNotebookRaw(false);
    setStagingNotice(null);
    try {
      const doc = await props.bridge.readNotebookEntry(
        {
          serverId,
          lane: notebookLane(),
          tier: entry.tier,
          entryId: entry.id,
        },
        { signal: combined.signal },
      );
      if (!isCurrentRun(controller, sessionKey) || mySeq !== notebookReadSeq) return;
      setNotebookDetail(doc);
    } catch (err) {
      if (isCurrentRun(controller, sessionKey) && mySeq === notebookReadSeq) {
        setNotebookError(err instanceof Error ? err.message : String(err));
      }
    } finally {
      combined.cleanup();
      notebookReadInFlight.delete(controller);
    }
  };

  // P0: the list the Knowledge tier renders. The group filter is client-side;
  // the probe returns the whole tier (capped at 250 rows).
  const notebookVisibleEntries = createMemo(() => {
    const list = notebookList()?.entries ?? [];
    const filter = notebookGroupFilter();
    if (notebookTier() !== "skills" || filter === "all") return list;
    return list.filter((item) => item.group === filter);
  });

  const refreshModelSettings = async () => {
    if (settingsBusy() || typeof props.bridge.getModelSettings !== "function") return;
    setSettingsBusy(true);
    try {
      const res = await props.bridge.getModelSettings({ serverId: props.serverId });
      if (res.ok) {
        setModelSettings(res);
        setSettingsMain(res.settings.mainModel);
        setSettingsMemory(res.settings.memoryModel);
        setSettingsProvider(res.settings.memoryProvider);
        setSettingsNotice(null);
      } else {
        setSettingsNotice({ ok: false, text: res.message || "Could not read model settings" });
      }
    } finally {
      setSettingsBusy(false);
    }
  };

  const saveMainModel = async () => {
    if (settingsBusy() || typeof props.bridge.setModelSettings !== "function") return;
    const model = settingsMain().trim();
    if (!model) {
      setSettingsNotice({ ok: false, text: "Enter a main model first." });
      return;
    }
    setSettingsBusy(true);
    setSettingsNotice(null);
    try {
      // Main only: never send a half-typed Memory field with it.
      const res = await props.bridge.setModelSettings({
        serverId: props.serverId,
        mainModel: model,
        verify: false,
      });
      if (res.ok) {
        setModelSettings(res);
        setSettingsMain(res.settings.mainModel);
      }
      setSettingsNotice({ ok: res.ok, text: res.message || (res.ok ? "Saved" : "Save failed") });
    } finally {
      setSettingsBusy(false);
    }
  };

  const saveMemoryModel = async () => {
    if (settingsBusy() || typeof props.bridge.setModelSettings !== "function") return;
    const model = settingsMemory().trim();
    if (!model) {
      setSettingsNotice({ ok: false, text: "Enter a memory model first." });
      return;
    }
    setSettingsBusy(true);
    setSettingsNotice(null);
    try {
      // The backend verifies before writing; a failed verify writes nothing.
      const res = await props.bridge.setModelSettings({
        serverId: props.serverId,
        memoryModel: model,
        memoryProvider: settingsProvider().trim(),
        verify: true,
      });
      if (res.ok) {
        setModelSettings(res);
        setSettingsMemory(res.settings.memoryModel);
        setSettingsProvider(res.settings.memoryProvider);
      }
      setSettingsNotice({ ok: res.ok, text: res.message || (res.ok ? "Saved and verified" : "Verification failed") });
    } finally {
      setSettingsBusy(false);
    }
  };

  const verifyMemoryModel = async () => {
    if (settingsBusy() || typeof props.bridge.verifyModelSetting !== "function") return;
    const model = settingsMemory().trim();
    if (!model) {
      setSettingsNotice({ ok: false, text: "Enter a memory model first." });
      return;
    }
    setSettingsBusy(true);
    setSettingsNotice(null);
    try {
      const res = await props.bridge.verifyModelSetting({
        serverId: props.serverId,
        model,
        provider: settingsProvider().trim() || undefined,
      });
      setSettingsNotice({ ok: res.ok, text: res.message || (res.ok ? "Verified" : "Verification failed") });
    } finally {
      setSettingsBusy(false);
    }
  };

  const refreshNotebook = async (opts: { readonly tier?: MemoryTier; readonly lane?: string; readonly force?: boolean } = {}) => {
    if (typeof props.bridge.listNotebook !== "function") return;
    const targetLane = opts.lane ?? notebookLane();
    if (!targetLane) return;
    const targetTier = opts.tier ?? notebookTier();
    if (!opts.force && notebookListInFlight.size > 0) return;
    if (opts.force) {
      abortControllers(notebookListInFlight);
    }
    const mySeq = ++notebookListSeq;
    const serverId = props.serverId;
    const sessionKey = props.sessionKey;
    const controller = new AbortController();
    notebookListInFlight.add(controller);
    const combined = props.combineSignals(controller.signal, props.rootSignal);
    setNotebookLoading(true);
    setNotebookError("");
    try {
      const res = await props.bridge.listNotebook(
        {
          serverId,
          lane: targetLane,
          tier: targetTier,
          query: notebookQuery().trim() || undefined,
        },
        { signal: combined.signal },
      );
      if (!isCurrentRun(controller, sessionKey) || mySeq !== notebookListSeq) return;
      setNotebookList(res);
      if (!res.ok) {
        setNotebookError(res.message || "Failed to load notebook tier");
      }
      const curId = selectedNotebookId();
      const stillPresent = res.entries.find((e) => e.id === curId && e.tier === targetTier);
      if (stillPresent) {
        if (!notebookDetail() || notebookDetail()!.id !== stillPresent.id || notebookDetail()!.tier !== targetTier) {
          void openNotebookEntry(stillPresent);
        }
      } else if (res.entries.length > 0) {
        void openNotebookEntry(res.entries[0]);
      } else {
        abortControllers(notebookReadInFlight);
        notebookReadSeq += 1;
        setSelectedNotebookId("");
        setNotebookDetail(null);
      }
    } catch (err) {
      if (isCurrentRun(controller, sessionKey) && mySeq === notebookListSeq) {
        setNotebookError(err instanceof Error ? err.message : String(err));
      }
    } finally {
      combined.cleanup();
      notebookListInFlight.delete(controller);
      if (!props.rootSignal.aborted && props.sessionKey === sessionKey) {
        setNotebookLoading(notebookListInFlight.size > 0);
      }
    }
  };

  const refreshCollegium = async (profileOverride?: string) => {
    if (typeof props.bridge.getCollegiumStatus !== "function") return;
    abortControllers(collegiumStatusInFlight);
    const mySeq = ++collegiumStatusSeq;
    const serverId = props.serverId;
    const sessionKey = props.sessionKey;
    const controller = new AbortController();
    collegiumStatusInFlight.add(controller);
    const combined = props.combineSignals(controller.signal, props.rootSignal);
    try {
      const res = await props.bridge.getCollegiumStatus(
        {
          serverId,
          profile: (profileOverride ?? collegiumProfile()) || undefined,
        },
        { signal: combined.signal },
      );
      if (!isCurrentRun(controller, sessionKey) || mySeq !== collegiumStatusSeq) return;
      setCollegiumStatus(res);
      if (!collegiumProfile() && res.profile) {
        setCollegiumProfile(res.profile);
      }
    } catch {
      // ignore transient status errors
    } finally {
      combined.cleanup();
      collegiumStatusInFlight.delete(controller);
    }
  };

  const runStagingAction = async (entryId: string, action: StagingEntryAction) => {
    if (!notebookLane() || stagingBusy() || typeof props.bridge.actStagingEntry !== "function") return;
    const serverId = props.serverId;
    const sessionKey = props.sessionKey;
    const controller = new AbortController();
    stagingInFlight.add(controller);
    const combined = props.combineSignals(controller.signal, props.rootSignal);
    setStagingBusy(true);
    try {
      const res = await props.bridge.actStagingEntry(
        {
          serverId,
          lane: notebookLane(),
          entryId,
          action,
        },
        { signal: combined.signal },
      );
      if (!isCurrentRun(controller, sessionKey)) return;
      setStagingNotice(res);
      if (res.ok) {
        if (action === "confirm" || action === "confirm_acknowledge" || action === "reject") {
          setSelectedNotebookId("");
          setNotebookDetail(null);
        }
        await refreshNotebook({ force: true });
      }
    } catch (err) {
      if (isCurrentRun(controller, sessionKey)) {
        setStagingNotice({
          ok: false,
          status: "error",
          action,
          entryId,
          destPath: "",
          message: err instanceof Error ? err.message : String(err),
          conflictCandidates: [],
        });
      }
    } finally {
      combined.cleanup();
      stagingInFlight.delete(controller);
      if (!props.rootSignal.aborted && props.sessionKey === sessionKey) {
        setStagingBusy(stagingInFlight.size > 0);
      }
    }
  };

  const triggerObservePage = async (page: CollegiumObservePage) => {
    if (collegiumBusy() || typeof props.bridge.openCollegiumObserve !== "function") return;
    const serverId = props.serverId;
    const sessionKey = props.sessionKey;
    const controller = new AbortController();
    collegiumActionInFlight.add(controller);
    const combined = props.combineSignals(controller.signal, props.rootSignal);
    setCollegiumBusy(true);
    try {
      const res = await props.bridge.openCollegiumObserve(
        {
          serverId,
          profile: collegiumProfile() || undefined,
          page,
        },
        { signal: combined.signal },
      );
      if (!isCurrentRun(controller, sessionKey)) return;
      if (res.ok && res.url) {
        if (typeof props.openExternalUrl === "function") {
          props.openExternalUrl(res.url);
        }
        setCollegiumNotice({
          ok: true,
          text: `${res.message} (${res.memberId || collegiumProfile() || "member"})`,
        });
      } else {
        setCollegiumNotice({ ok: false, text: res.message || "Failed to open Observatory" });
      }
    } catch (err) {
      if (isCurrentRun(controller, sessionKey)) {
        setCollegiumNotice({ ok: false, text: err instanceof Error ? err.message : String(err) });
      }
    } finally {
      combined.cleanup();
      collegiumActionInFlight.delete(controller);
      if (!props.rootSignal.aborted && props.sessionKey === sessionKey) {
        setCollegiumBusy(collegiumActionInFlight.size > 0);
      }
    }
  };

  const runPreviewDraft = async (draftId: string) => {
    if (collegiumBusy() || typeof props.bridge.previewCollegiumDraft !== "function") return;
    const serverId = props.serverId;
    const sessionKey = props.sessionKey;
    const controller = new AbortController();
    collegiumActionInFlight.add(controller);
    const combined = props.combineSignals(controller.signal, props.rootSignal);
    setCollegiumBusy(true);
    try {
      const res = await props.bridge.previewCollegiumDraft(
        {
          serverId,
          profile: collegiumProfile() || undefined,
          draftId,
        },
        { signal: combined.signal },
      );
      if (!isCurrentRun(controller, sessionKey)) return;
      setPreviewDraft(res);
      setCollegiumNotice({
        ok: res.ok,
        text: res.ok ? `Loaded preview for ${res.draftId}` : res.message,
      });
    } catch (err) {
      if (isCurrentRun(controller, sessionKey)) {
        setCollegiumNotice({ ok: false, text: err instanceof Error ? err.message : String(err) });
      }
    } finally {
      combined.cleanup();
      collegiumActionInFlight.delete(controller);
      if (!props.rootSignal.aborted && props.sessionKey === sessionKey) {
        setCollegiumBusy(collegiumActionInFlight.size > 0);
      }
    }
  };

  const copyCollegiumCommand = (command: string) => {
    if (!command || typeof props.copyText !== "function") return;
    props.copyText(command);
    setCollegiumNotice({
      ok: true,
      text: "Copied H1 terminal command to clipboard. Run it in an interactive terminal.",
    });
  };

  const copyAndOpenTerminal = (command: string) => {
    copyCollegiumCommand(command);
    props.openTerminal?.();
  };

  const terminalTitle = (): string => {
    const key = props.terminalKeybind?.() ?? "";
    return key
      ? `Toggle OpenCode's terminal pane (${key})`
      : "Toggle OpenCode's terminal pane";
  };

  // Selected artifact as chat context. Project and size come from the list entry
  // when present, else from the loaded document.
  const selectedArtifactChatInfo = (): ArtifactChatInfo | null => {
    const relPath = selectedArtifactPath();
    if (!relPath) return null;
    const entry = artifactsList()?.artifacts.find((a) => a.relPath === relPath);
    const loaded = artifactContent();
    const loadedMatch = loaded && loaded.relPath === relPath ? loaded : null;
    const lane = loadedMatch?.lane || artifactsList()?.lane || artifactLane();
    if (!lane) return null;
    return {
      lane,
      laneRoot: artifactsList()?.laneRoot ?? "",
      relPath,
      name: entry?.name || loadedMatch?.name || relPath.split("/").pop() || relPath,
      category: entry?.category || loadedMatch?.category || "data",
      sizeBytes: entry?.sizeBytes ?? loadedMatch?.sizeBytes ?? 0,
    };
  };

  const addArtifactToChat = () => {
    const info = selectedArtifactChatInfo();
    if (!info || typeof props.attachChatNote !== "function") return;
    props.attachChatNote(buildArtifactChatNote(info, props.chatOrigin || "magnolia.desktop"));
  };

  const insertArtifactPath = () => {
    const info = selectedArtifactChatInfo();
    if (!info || typeof props.insertChatText !== "function") return;
    props.insertChatText(artifactInsertText(info));
  };

  const isCurrentRun = (controller: AbortController, sessionKey: string): boolean =>
    !props.rootSignal.aborted &&
    !controller.signal.aborted &&
    props.sessionKey === sessionKey;

  const refreshWatch = async (opts: { readonly force?: boolean } = {}) => {
    const lane = selectedLane();
    if (!lane) {
      setSnapshot(null);
      setWatchError("");
      return;
    }
    if (!opts.force && pollInFlight.size > 0) return;
    if (opts.force) {
      abortPolls();
    }
    const mySeq = ++watchSeq;
    const serverId = props.serverId;
    const sessionKey = props.sessionKey;
    const controller = new AbortController();
    pollInFlight.add(controller);
    const combined = props.combineSignals(controller.signal, props.rootSignal);
    setPollingWatch(true);
    try {
      const res = await props.bridge.pollWatch(
        {
          serverId,
          lane,
          goalId: selectedGoalId() || undefined,
          statusFilter: statusFilter(),
        },
        { signal: combined.signal },
      );
      if (!isCurrentRun(controller, sessionKey) || mySeq !== watchSeq) return;
      setSnapshot(res);
      setWatchError("");
      if (res.activeGoal && !selectedGoalId()) {
        setSelectedGoalId(res.activeGoal.goalId);
      }
    } catch (err) {
      if (isCurrentRun(controller, sessionKey) && mySeq === watchSeq) {
        setWatchError(err instanceof Error ? err.message : String(err));
      }
    } finally {
      combined.cleanup();
      pollInFlight.delete(controller);
      if (!props.rootSignal.aborted && props.sessionKey === sessionKey) {
        setPollingWatch(pollInFlight.size > 0);
      }
    }
  };

  const ackInboxEntry = async (entryId: string) => {
    if (!entryId || ackingInboxId()) return;
    const serverId = props.serverId;
    const sessionKey = props.sessionKey;
    const controller = new AbortController();
    actionInFlight.add(controller);
    const combined = props.combineSignals(controller.signal, props.rootSignal);
    setAckingInboxId(entryId);
    setInboxNotice("");
    try {
      const res = await props.bridge.ackFrontInbox(
        { serverId, ids: [entryId] },
        { signal: combined.signal },
      );
      if (props.sessionKey !== sessionKey) return; // session switched mid-request
      setInboxNotice(res.ok ? `Acked ${entryId}` : res.message);
      if (res.ok) await refreshWatch({ force: true });
    } catch (err) {
      if (props.sessionKey === sessionKey) {
        setInboxNotice(err instanceof Error ? err.message : String(err));
      }
    } finally {
      combined.cleanup();
      actionInFlight.delete(controller);
      if (props.sessionKey === sessionKey) setAckingInboxId("");
    }
  };

  // Rebind when the session changes. `project()` may resolve from the health
  // probe (repo-root sessions), so guard against resetting on every health
  // refresh: only a session or project change is a rebind.
  let boundSessionKey: string | null = null;
  let boundProject: string | null = null;
  let boundServerId: string | null = null;
  createEffect(() => {
    const sessionKey = props.sessionKey;
    const project = props.project();
    const serverId = props.serverId;
    if (
      sessionKey === boundSessionKey &&
      project === boundProject &&
      serverId === boundServerId
    ) {
      return;
    }
    boundSessionKey = sessionKey;
    boundProject = project;
    boundServerId = serverId;
    untrack(() => {
      watchSeq += 1;
      artifactListSeq += 1;
      artifactReadSeq += 1;
      notebookListSeq += 1;
      notebookReadSeq += 1;
      collegiumStatusSeq += 1;
      abortAllInFlight();
      setSnapshot(null);
      setWatchError("");
      setPollingWatch(false);
      setActionBusy(false);
      setActionNotice(null);
      setFetchedDetail(null);
      // Per-session view state survives a tab switch; restore it only when it
      // belongs to this session's project. `notebookLane` is always the
      // project, because the notebook includes the write path.
      const scope = resolveSessionScope(props.molViewerActive?.get(sessionKey), project);
      if (scope.viewTab) setViewTab(scope.viewTab as WatchViewTab);
      // The active project is the session's project. Never fall back to the
      // server's "best lane" or to "front" when the session names a project.
      setSelectedLane(project);
      setSelectedGoalId("");
      setProbe("Not probed yet");
      setGate("Not tested yet");
      setProbing(false);
      setTesting(false);
      setArtifactLane(scope.artifactLane);
      setArtifactsList(null);
      setArtifactsError("");
      setArtifactsLoading(false);
      setArtifactWorkItem("");
      setSelectedArtifactPath(scope.selectedArtifactPath);
      setArtifactContent(null);
      setArtifactReading(false);
      setNotebookLane(scope.notebookLane);
      setSelectedNotebookId("");
      setNotebookDetail(null);
      setNotebookList(null);
      setNotebookLoading(false);
      setNotebookError("");
      setStagingBusy(false);
      setStagingNotice(null);
      setCollegiumStatus(null);
      setCollegiumProfile("");
      setCollegiumBusy(false);
      setCollegiumNotice(null);
      setPreviewDraft(null);
      setAckingInboxId("");
      setInboxNotice("");
      if (project) {
        void refreshWatch({ force: true });
        if (viewTab() === "artifacts") {
          void refreshArtifacts({ lane: project, workItemId: "", force: true });
        }
        if (viewTab() === "notebook") {
          void refreshNotebook({ lane: project, force: true });
        }
      }
    });
  });

  // Persist after the rebind effect above. In Solid, effects run in
  // registration order, so this must not write the previous session's view
  // state under the new session key.
  createEffect(() => {
    props.molViewerActive?.set(props.sessionKey, {
      viewTab: viewTab(),
      artifactLane: artifactLane(),
      selectedArtifactPath: selectedArtifactPath(),
    });
  });

  const pollTimer = setInterval(() => {
    if (!autoPoll() || props.rootSignal.aborted) return;
    if (typeof document !== "undefined" && document.hidden) return;
    if (!selectedLane()) return;
    void refreshWatch();
  }, WATCH_POLL_MS);
  if (typeof pollTimer === "object" && "unref" in pollTimer) {
    pollTimer.unref();
  }

  onCleanup(() => {
    watchSeq += 1;
    artifactListSeq += 1;
    artifactReadSeq += 1;
    notebookListSeq += 1;
    notebookReadSeq += 1;
    collegiumStatusSeq += 1;
    if (activeDragCleanup) {
      activeDragCleanup();
      activeDragCleanup = null;
    }
    clearInterval(pollTimer);
    abortAllInFlight();
  });

  const clampPx = (value: number, min: number, max: number): number =>
    Math.max(min, Math.min(max, Math.round(value)));

  const startVerticalDrag = (
    event: MouseEvent,
    currentHeight: number,
    minPx: number,
    maxPx: number,
    setHeight: (next: number) => void,
  ) => {
    event.preventDefault();
    if (activeDragCleanup) {
      activeDragCleanup();
      activeDragCleanup = null;
    }
    if (typeof window === "undefined") return;
    const startY = event.clientY;
    setDraggingResize(true);
    const onMove = (moveEv: MouseEvent) => {
      setHeight(clampPx(currentHeight + (moveEv.clientY - startY), minPx, maxPx));
    };
    const cleanup = () => {
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", cleanup);
      window.removeEventListener("blur", cleanup);
      setDraggingResize(false);
      if (activeDragCleanup === cleanup) {
        activeDragCleanup = null;
      }
    };
    activeDragCleanup = cleanup;
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", cleanup);
    window.addEventListener("blur", cleanup);
  };

  const sizeBtnStyle: Record<string, string | number> = {
    padding: "1px 6px",
    "font-size": "10.5px",
    "line-height": "1.3",
    "border-radius": "4px",
    border: "1px solid var(--border-weak-base, rgba(128,128,128,0.35))",
    background: "transparent",
    color: "inherit",
    cursor: "pointer",
  };

  const dragHandleStyle: Record<string, string | number> = {
    height: "10px",
    display: "flex",
    "align-items": "center",
    "justify-content": "center",
    cursor: "ns-resize",
    "user-select": "none",
    opacity: 0.65,
    "margin-top": "2px",
  };

  const runAction = async (
    label: string,
    fn: (signal: AbortSignal) => Promise<WatchActionResult>,
    onSuccess?: (res: WatchActionResult) => void,
  ) => {
    if (actionBusy()) return;
    const serverId = props.serverId;
    const sessionKey = props.sessionKey;
    const controller = new AbortController();
    actionInFlight.add(controller);
    const combined = props.combineSignals(controller.signal, props.rootSignal);
    setActionBusy(true);
    try {
      const res = await fn(combined.signal);
      if (!isCurrentRun(controller, sessionKey)) return;
      setActionNotice({
        ok: res.ok,
        text: res.ok
          ? `${label}: ${res.message}${res.usedPty ? " (PTY verified)" : ""}`
          : `${label} refused (${res.exitCode}): ${res.message}`,
      });
      if (res.ok && onSuccess) {
        onSuccess(res);
      }
      await refreshWatch({ force: true });
    } catch (err) {
      if (isCurrentRun(controller, sessionKey)) {
        setActionNotice({
          ok: false,
          text: `${label} error: ${err instanceof Error ? err.message : String(err)}`,
        });
      }
    } finally {
      combined.cleanup();
      actionInFlight.delete(controller);
      if (!props.rootSignal.aborted && props.sessionKey === sessionKey) {
        setActionBusy(actionInFlight.size > 0);
      }
    }
  };

  const runProbe = async () => {
    const serverId = props.serverId;
    const sessionKey = props.sessionKey;
    const controller = new AbortController();
    probeInFlight.add(controller);
    const combined = props.combineSignals(controller.signal, props.rootSignal);
    setProbing(true);
    try {
      const res = await props.bridge.probeEnvironment(
        { serverId },
        { signal: combined.signal },
      );
      if (!isCurrentRun(controller, sessionKey)) return;
      setProbe(
        res.ok
          ? `os=${res.os} mode=${res.mode} sameMachine=${res.sameMachine} front=${res.frontAvailable} (${res.message})`
          : `Probe failed: ${res.message}`,
      );
    } catch (err) {
      if (isCurrentRun(controller, sessionKey)) {
        setProbe(`Probe error: ${String(err)}`);
      }
    } finally {
      combined.cleanup();
      probeInFlight.delete(controller);
      if (isCurrentRun(controller, sessionKey)) {
        setProbing(probeInFlight.size > 0);
      }
    }
  };

  const runGate = async () => {
    const serverId = props.serverId;
    const sessionKey = props.sessionKey;
    const controller = new AbortController();
    gateInFlight.add(controller);
    const combined = props.combineSignals(controller.signal, props.rootSignal);
    setTesting(true);
    try {
      const res = await props.bridge.runPtyGateSelfTest(
        { serverId },
        { signal: combined.signal },
      );
      if (!isCurrentRun(controller, sessionKey)) return;
      setGate(res.ok ? `PASS (${res.detail})` : `FAIL (${res.detail})`);
    } catch (err) {
      if (isCurrentRun(controller, sessionKey)) {
        setGate(`Gate error: ${String(err)}`);
      }
    } finally {
      combined.cleanup();
      gateInFlight.delete(controller);
      if (isCurrentRun(controller, sessionKey)) {
        setTesting(gateInFlight.size > 0);
      }
    }
  };

  const ws = () => props.workspace();
  const h = () => props.health();
  const snap = () => snapshot();
  const goal = (): WatchGoalDetail | null => snap()?.activeGoal ?? null;

  const laneNames = createMemo(
    () => (snap()?.lanes ?? []).map((l) => l.name),
    undefined,
    { equals: (a, b) => a.length === b.length && a.every((v, i) => v === b[i]) },
  );
  const laneByName = createMemo(() => {
    const map = new Map<string, WatchLaneInfo>();
    for (const l of snap()?.lanes ?? []) {
      map.set(l.name, l);
    }
    return map;
  });
  // The session's project leads the list even when `front.lanes()` does not
  // know it yet (unregistered projects are still real projects for the panel).
  const projectChoices = createMemo(() => {
    const list = [props.project(), ...laneNames()].filter((name) => Boolean(name));
    return [...new Set(list)];
  });
  const currentLane = () => selectedLane() || props.project() || snap()?.selectedLane || "";

  const goalIds = createMemo(
    () => (snap()?.goals ?? []).map((g) => g.goalId),
    undefined,
    { equals: (a, b) => a.length === b.length && a.every((v, i) => v === b[i]) },
  );
  const goalById = createMemo(() => {
    const map = new Map<string, WatchGoalListItem>();
    for (const g of snap()?.goals ?? []) {
      map.set(g.goalId, g);
    }
    return map;
  });
  const currentGoalId = () => selectedGoalId() || goal()?.goalId || "";

  let laneSelectEl: HTMLSelectElement | undefined;
  let goalSelectEl: HTMLSelectElement | undefined;

  createEffect(() => {
    const lanes = projectChoices();
    const target = currentLane();
    queueMicrotask(() => {
      if (props.rootSignal.aborted || !laneSelectEl) return;
      if (target && lanes.includes(target) && laneSelectEl.value !== target) {
        laneSelectEl.value = target;
      }
    });
  });

  createEffect(() => {
    const ids = goalIds();
    const target = currentGoalId();
    queueMicrotask(() => {
      if (props.rootSignal.aborted || !goalSelectEl) return;
      if (target && ids.includes(target) && goalSelectEl.value !== target) {
        goalSelectEl.value = target;
      }
    });
  });

  const standalonePendingJobs = () =>
    (snap()?.jobs ?? []).filter((j) => Boolean(j.pendingNonce) && !j.goalId);

  const settingsInputStyle = (): Record<string, string | number> => ({
    padding: "4px 7px",
    "font-size": "11px",
    "border-radius": "4px",
    border: "1px solid var(--border-weak-base, rgba(128,128,128,0.35))",
    background: "transparent",
    color: "inherit",
    "min-width": "220px",
    "font-family": "monospace",
  });

  const tabButtonStyle = (tab: WatchViewTab): Record<string, string | number> => ({
    padding: "4px 9px",
    "border-radius": "5px",
    "font-size": "11.5px",
    "font-weight": viewTab() === tab ? 600 : 500,
    border:
      viewTab() === tab
        ? "1px solid var(--border-strong-base, rgba(128,128,128,0.5))"
        : "1px solid transparent",
    background:
      viewTab() === tab ? "rgba(128,128,128,0.16)" : "transparent",
    cursor: "pointer",
  });

  const renderPendingGoalCard = (p: WatchPendingGoalApproval, activeGoal: WatchGoalDetail) => {
    const remRounds = Math.max(0, activeGoal.budgetCaps.maxRounds - activeGoal.round);
    const remCost = Math.max(0, activeGoal.budgetCaps.maxCostUsd - activeGoal.budgetUsed.costUsd);
    const remTokens = Math.max(0, activeGoal.budgetCaps.maxTokens - activeGoal.budgetUsed.tokens);
    return (
      <div
        style={{
          ...cardStyle,
          border: "1px solid rgba(217, 119, 6, 0.55)",
          background: "rgba(217, 119, 6, 0.08)",
        }}
      >
        <div style={{ display: "flex", "justify-content": "space-between", "align-items": "center", gap: "6px" }}>
          <span style={{ "font-weight": 700, "font-size": "12px", color: "#d97706" }}>
            APPROVAL REQUIRED · Round {p.round} · {p.step.toUpperCase()}
          </span>
          <span style={{ "font-family": "monospace", "font-size": "11px" }}>{p.workItem}</span>
        </div>
        <div style={{ "font-size": "11px", display: "flex", "flex-direction": "column", gap: "2px" }}>
          <div>
            <strong>Project:</strong> {p.lane} · <strong>Hash:</strong>{" "}
            <span title={p.contentHash} style={{ "font-family": "monospace" }}>
              {p.contentHash.slice(0, 16)}…
            </span>
          </div>
          <div>
            <strong>Targets:</strong>{" "}
            <span style={{ "font-family": "monospace" }}>
              {p.targets.length > 0 ? p.targets.join(", ") : "(none listed)"}
            </span>
          </div>
          <Show when={p.verify.length > 0}>
            <div>
              <strong>Verify:</strong>{" "}
              <span style={{ "font-family": "monospace" }}>{p.verify.join(" ")}</span>
            </div>
          </Show>
          <div style={{ opacity: 0.85 }}>
            <strong>Remaining budget:</strong> {remRounds} rounds · {remTokens.toLocaleString()} tok · $
            {remCost.toFixed(2)}
          </div>
        </div>
        <Show when={p.requestSummary}>
          <pre style={monoPreStyle}>{p.requestSummary}</pre>
        </Show>
        <Show when={p.patchPreview}>
          <div style={{ "font-size": "10.5px", "font-weight": 600 }}>
            Patch Preview {p.patchTruncated ? "(truncated to 12 KB)" : ""}
          </div>
          <pre style={monoPreStyle}>{p.patchPreview}</pre>
        </Show>
        <div style={{ display: "flex", gap: "6px", "align-items": "center", "flex-wrap": "wrap" }}>
          <input
            type="text"
            placeholder="Optional rejection reason…"
            value={rejectReason()}
            onInput={(e: Event) => setRejectReason((e.target as HTMLInputElement).value)}
            style={{
              flex: "1 1 130px",
              "min-width": "110px",
              padding: "4px 6px",
              "font-size": "11px",
              "border-radius": "4px",
              border: "1px solid var(--border-weak-base, rgba(128,128,128,0.35))",
              background: "transparent",
              color: "inherit",
            }}
          />
          <props.ui.Button
            size="small"
            variant="ghost"
            busy={actionBusy()}
            onClick={() =>
              void runAction(
                `Reject ${p.step}`,
                (signal) =>
                  props.bridge.rejectGoalStep(
                    {
                      serverId: props.serverId,
                      lane: p.lane,
                      goalId: p.goalId,
                      round: p.round,
                      step: p.step,
                      reason: rejectReason(),
                    },
                    { signal },
                  ),
                () => setRejectReason(""),
              )
            }
          >
            Reject
          </props.ui.Button>
          <props.ui.Button
            size="small"
            variant="contrast"
            busy={actionBusy()}
            onClick={() =>
              void runAction(`Approve ${p.step}`, (signal) =>
                props.bridge.approveGoalStep(
                  {
                    serverId: props.serverId,
                    lane: p.lane,
                    goalId: p.goalId,
                    round: p.round,
                    step: p.step,
                    nonce: p.nonce,
                  },
                  { signal },
                ),
              )
            }
          >
            Approve (PTY)
          </props.ui.Button>
        </div>
      </div>
    );
  };

  const renderPendingJobCard = (j: WatchJobItem, lane: string) => (
    <div
      style={{
        ...cardStyle,
        border: "1px solid rgba(217, 119, 6, 0.55)",
        background: "rgba(217, 119, 6, 0.08)",
      }}
    >
      <div style={{ display: "flex", "justify-content": "space-between", "align-items": "center" }}>
        <span style={{ "font-weight": 700, "font-size": "11.5px", color: "#d97706" }}>
          APPROVAL REQUIRED · {j.protocol}
        </span>
        <span style={{ "font-family": "monospace", "font-size": "11px" }}>{j.workItemId}</span>
      </div>
      <div style={{ "font-size": "11px" }}>
        <strong>Project:</strong> {lane} · <strong>Hash:</strong>{" "}
        <span title={j.contentHash} style={{ "font-family": "monospace" }}>
          {j.contentHash.slice(0, 16)}…
        </span>
      </div>
      <Show when={j.targets.length > 0}>
        <div style={{ "font-size": "11px" }}>
          <strong>Targets:</strong> <span style={{ "font-family": "monospace" }}>{j.targets.join(", ")}</span>
        </div>
      </Show>
      <Show when={j.patchPreview}>
        <pre style={monoPreStyle}>{j.patchPreview}</pre>
      </Show>
      <div style={{ display: "flex", gap: "6px", "justify-content": "flex-end" }}>
        <Show when={j.kind === "change"}>
          <props.ui.Button
            size="small"
            variant="ghost"
            busy={actionBusy()}
            onClick={() =>
              void runAction(`Stop ${j.workItemId}`, (signal) =>
                props.bridge.controlWorkItem(
                  {
                    serverId: props.serverId,
                    lane,
                    workItemId: j.workItemId,
                    action: "stop",
                  },
                  { signal },
                ),
              )
            }
          >
            Stop
          </props.ui.Button>
        </Show>
        <props.ui.Button
          size="small"
          variant="contrast"
          busy={actionBusy()}
          onClick={() =>
            void runAction(`Approve ${j.workItemId}`, (signal) =>
              props.bridge.approveWorkItem(
                {
                  serverId: props.serverId,
                  lane,
                  kind: j.kind,
                  workItemId: j.workItemId,
                  nonce: j.pendingNonce || "",
                },
                { signal },
              ),
            )
          }
        >
          Approve (PTY)
        </props.ui.Button>
      </div>
    </div>
  );

  return (
    <div
      style={{
        padding: "10px 12px",
        display: "flex",
        "flex-direction": "column",
        gap: "8px",
        "font-size": "12px",
      }}
    >
      {/* Panel header */}
      <div style={{ display: "flex", "align-items": "center", "justify-content": "space-between", gap: "6px" }}>
        <div style={{ display: "flex", "align-items": "center", gap: "6px", "min-width": 0 }}>
          <strong>{props.t("panel.title")}</strong>
          <span style={props.modeBadgeStyle(ws().workspaceMode)}>
            {ws().project || ws().workspaceLabel}
          </span>
        </div>
        <div style={{ display: "flex", "align-items": "center", gap: "4px" }}>
          <Show when={typeof props.openTerminal === "function"}>
            <button
              type="button"
              aria-label="Toggle terminal"
              onClick={() => props.openTerminal?.()}
              style={{
                padding: "2px 6px",
                "border-radius": "4px",
                "font-size": "10.5px",
                border: "1px solid var(--border-weak-base, rgba(128,128,128,0.35))",
                background: "transparent",
                color: "inherit",
                cursor: "pointer",
              }}
              title={terminalTitle()}
            >
              Terminal
            </button>
          </Show>
          <button
            type="button"
            onClick={() => setAutoPoll((v) => !v)}
            style={{
              padding: "2px 6px",
              "border-radius": "4px",
              "font-size": "10.5px",
              border: "1px solid var(--border-weak-base, rgba(128,128,128,0.35))",
              background: autoPoll() ? "rgba(22,163,74,0.12)" : "transparent",
              color: "inherit",
              cursor: "pointer",
            }}
            title="Toggle 5-second automatic Watch polling"
          >
            {autoPoll() ? "Auto 5s" : "Paused"}
          </button>
          <RefreshIconButton
            ui={props.ui}
            title="Refresh Watch now"
            spinning={pollingWatch()}
            onClick={() => void refreshWatch({ force: true })}
          />
        </div>
      </div>

      <Show when={!props.project()}>
        <div style={cardStyle}>
          <strong>Not a Magnolia project</strong>
          <div style={{ "font-size": "11px" }}>
            This session is not inside a Magnolia project
            {props.sessionDirectory ? ` (${props.sessionDirectory})` : ""}. Open a
            project directory, or create one with <code>magnolia &lt;name&gt;</code>.
          </div>
        </div>
      </Show>

      {/* View tabs */}
      <div style={{ display: "flex", gap: "4px", "border-bottom": "1px solid var(--border-weak-base, rgba(128,128,128,0.22))", "padding-bottom": "6px" }}>
        <button type="button" style={tabButtonStyle("watch")} onClick={() => setViewTab("watch")}>
          Watch
          <Show when={(snap()?.pendingCount ?? 0) > 0}>
            <span
              style={{
                "margin-left": "5px",
                padding: "0 5px",
                "border-radius": "9999px",
                background: "#d97706",
                color: "#fff",
                "font-size": "10px",
              }}
            >
              {snap()?.pendingCount}
            </span>
          </Show>
        </button>
        <button type="button" style={tabButtonStyle("jobs")} onClick={() => setViewTab("jobs")}>
          Jobs & Rounds ({snap()?.totalJobs ?? 0})
        </button>
        <button
          type="button"
          style={tabButtonStyle("artifacts")}
          onClick={() => {
            setViewTab("artifacts");
            void refreshArtifacts({ force: true });
          }}
        >
          Artifacts{artifactsList() ? ` (${artifactsList()!.artifacts.length})` : ""}
        </button>
        <button
          type="button"
          style={tabButtonStyle("notebook")}
          onClick={() => {
            setViewTab("notebook");
            void refreshNotebook({ force: true });
            void refreshCollegium();
          }}
        >
          Notebook{notebookList() ? ` (${notebookList()!.counts.staging})` : ""}
        </button>
        <button type="button" style={tabButtonStyle("diagnostics")} onClick={() => setViewTab("diagnostics")}>
          Diagnostics
        </button>
        <button
          type="button"
          style={tabButtonStyle("settings")}
          onClick={() => {
            setViewTab("settings");
            void refreshModelSettings();
          }}
        >
          Settings
        </button>
      </div>

      {/* Project & Goal selectors. The project is the active session's
          project; choosing another one is an explicit override for this tab. */}
      <Show when={projectChoices().length > 0}>
        <div style={{ display: "flex", gap: "6px", "flex-wrap": "wrap" }}>
          <select
            ref={(el) => {
              laneSelectEl = el;
            }}
            aria-label="Magnolia project"
            value={currentLane()}
            onChange={(e: Event) => {
              const nextLane = (e.target as HTMLSelectElement).value;
              abortArtifactsInFlight();
              abortNotebookInFlight();
              artifactListSeq += 1;
              artifactReadSeq += 1;
              notebookListSeq += 1;
              notebookReadSeq += 1;
              setSelectedLane(nextLane);
              setSelectedGoalId("");
              setFetchedDetail(null);
              setArtifactsList(null);
              setArtifactWorkItem("");
              setSelectedArtifactPath("");
              setArtifactContent(null);
              setArtifactReading(false);
              setArtifactLane(nextLane);
              setNotebookLane(nextLane);
              setSelectedNotebookId("");
              setNotebookDetail(null);
              setNotebookList(null);
              setStagingNotice(null);
              setSnapshot(null);
              void refreshWatch({ force: true });
              if (viewTab() === "artifacts") {
                void refreshArtifacts({ lane: nextLane, workItemId: "", force: true });
              }
              if (viewTab() === "notebook") {
                void refreshNotebook({ lane: nextLane, force: true });
              }
            }}
            style={{
              flex: "1 1 110px",
              padding: "3px 6px",
              "font-size": "11px",
              "border-radius": "4px",
              border: "1px solid var(--border-weak-base, rgba(128,128,128,0.35))",
              background: "transparent",
              color: "inherit",
            }}
          >
            <For each={projectChoices()}>
              {(laneName) => {
                const info = () => laneByName().get(laneName);
                return (
                  <option value={laneName} selected={laneName === currentLane()}>
                    {laneName}
                    {(info()?.goalCount ?? 0) > 0 ? ` (${info()!.goalCount} goals)` : ""}
                    {(info()?.pendingCount ?? 0) > 0 ? ` (${info()!.pendingCount} pending)` : ""}
                    {info()?.alwaysOn ? " [always-on]" : ""}
                    {info()?.loopRunning ? " [live]" : ""}
                  </option>
                );
              }}
            </For>
          </select>
          <Show when={goalIds().length > 0}>
            <select
              ref={(el) => {
                goalSelectEl = el;
              }}
              aria-label="Magnolia goal"
              value={currentGoalId()}
              onChange={(e: Event) => {
                setSelectedGoalId((e.target as HTMLSelectElement).value);
                void refreshWatch({ force: true });
              }}
              style={{
                flex: "1 1 150px",
                padding: "3px 6px",
                "font-size": "11px",
                "border-radius": "4px",
                border: "1px solid var(--border-weak-base, rgba(128,128,128,0.35))",
                background: "transparent",
                color: "inherit",
              }}
            >
              <For each={goalIds()}>
                {(gid) => {
                  const info = () => goalById().get(gid);
                  return (
                    <option value={gid} selected={gid === currentGoalId()}>
                      {gid} [{info()?.phase ?? ""}]
                    </option>
                  );
                }}
              </For>
            </select>
          </Show>
        </div>
      </Show>

      {/* Action / Poll notices */}
      <Show when={actionNotice()}>
        {(notice) => (
          <div
            style={{
              padding: "6px 8px",
              "border-radius": "5px",
              "font-size": "11px",
              border: notice().ok ? "1px solid rgba(22,163,74,0.45)" : "1px solid rgba(220,38,38,0.5)",
              background: notice().ok ? "rgba(22,163,74,0.10)" : "rgba(220,38,38,0.10)",
              display: "flex",
              "justify-content": "space-between",
              gap: "8px",
            }}
          >
            <span>{notice().text}</span>
            <button
              type="button"
              onClick={() => setActionNotice(null)}
              style={{ border: "none", background: "transparent", cursor: "pointer", color: "inherit" }}
            >
              ×
            </button>
          </div>
        )}
      </Show>

      <Show when={watchError()}>
        <div style={{ "font-size": "11px", color: "#dc2626" }}>Watch poll error: {watchError()}</div>
      </Show>
      <Show when={snap()?.goalError}>
        <div style={{ "font-size": "11px", color: "#dc2626" }}>{snap()?.goalError}</div>
      </Show>

      {/* TAB 1: WATCH */}
      <Show when={viewTab() === "watch"}>
        <Show
          when={snap()}
          fallback={
            <div style={cardStyle}>
              <strong>Loading Magnolia Watch…</strong>
              <span style={{ "font-size": "11px", opacity: 0.8 }}>
                Querying lanes, goal runs, and pending approvals.
              </span>
            </div>
          }
        >
        <Show
          when={snap()?.ok !== false && snap()?.frontAvailable !== false}
          fallback={
            <div style={cardStyle}>
              <strong>
                {snap()?.ok === false
                  ? "Watch poll failed"
                  : "Front CLI not available in current repoRoot"}
              </strong>
              <span style={{ "font-size": "11px", opacity: 0.8 }}>
                {snap()?.message || "Point magnolia-desktop --repo-root to the Magnolia goal-mode tree (router_runner/front.py)."}
              </span>
            </div>
          }
        >
          {/* Phase 2 completion surface: unread front work without a chat turn. */}
          <Show when={(snap()?.inboxEntries ?? []).length > 0}>
            <div style={cardStyle}>
              <strong>
                Front inbox ({snap()!.inboxEntries.length} unread)
              </strong>
              <span style={{ "font-size": "11px", opacity: 0.85 }}>
                Read-only list. Ack removes the item from the digest and
                <code> front inbox</code>; full replies stay in their files.
              </span>
              <For each={snap()!.inboxEntries}>
                {(entry) => (
                  <div
                    style={{
                      display: "flex",
                      "align-items": "center",
                      gap: "6px",
                      "flex-wrap": "wrap",
                      "font-size": "11px",
                    }}
                  >
                    <span style={{ "font-family": "monospace", color: "#93c5fd" }}>
                      [{entry.category}] {entry.lane}
                      {entry.thread ? ` · ${entry.thread}` : ""} · {entry.id}
                      {entry.at ? ` · ${entry.at}` : ""}
                    </span>
                    <button
                      type="button"
                      disabled={ackingInboxId() === entry.id}
                      onClick={() => void ackInboxEntry(entry.id)}
                      style={{
                        "font-size": "10.5px",
                        padding: "1px 7px",
                        "border-radius": "4px",
                        border: "1px solid var(--border-weak-base, rgba(128,128,128,0.35))",
                        background: "transparent",
                        color: "inherit",
                        cursor: ackingInboxId() === entry.id ? "wait" : "pointer",
                      }}
                    >
                      {ackingInboxId() === entry.id ? "Acking…" : "Ack"}
                    </button>
                  </div>
                )}
              </For>
              <Show when={inboxNotice()}>
                <span style={{ "font-size": "10.5px", opacity: 0.85 }}>
                  {inboxNotice()}
                </span>
              </Show>
            </div>
          </Show>
          <Show
            when={
              (snap()?.inboxEntries ?? []).length === 0 &&
              (snap()?.inboxDigest ?? "").trim().length > 0
            }
          >
            <div style={cardStyle}>
              <strong>Front inbox digest</strong>
              <pre style={monoPreStyle}>{snap()!.inboxDigest}</pre>
            </div>
          </Show>

          <Show when={goal() && goal()!.pending}>
            {(p) => renderPendingGoalCard(p(), goal()!)}
          </Show>

          <For each={standalonePendingJobs()}>
            {(j) => renderPendingJobCard(j, snap()?.selectedLane || selectedLane())}
          </For>

          <Show
            when={goal()}
            fallback={(() => {
              const activeLaneName = () => currentLane() || props.project() || "project";
              const activeLaneInfo = () => laneByName().get(activeLaneName());
              const otherGoalLanes = () => (snap()?.lanes ?? []).filter((l) => l.goalCount > 0);
              const totalJobs = () => snap()?.totalJobs ?? 0;
              const lanePending = () => activeLaneInfo()?.pendingCount ?? 0;
              const filteredOutPending = () =>
                lanePending() > 0 &&
                standalonePendingJobs().length === 0 &&
                statusFilter() !== "all" &&
                statusFilter() !== "pending";
              return (
                <div style={cardStyle}>
                  <strong>
                    {totalJobs() > 0 || lanePending() > 0
                      ? `Always-On · ${activeLaneName()}`
                      : "No Goal Stores in Project"}
                  </strong>
                  <span style={{ "font-size": "11px", opacity: 0.85 }}>
                    {totalJobs() > 0 || lanePending() > 0
                      ? `${lanePending()} pending approval(s)${standalonePendingJobs().length > 0 ? " shown above" : ""} · ${totalJobs()} tracked job(s) · no front goal stores in ${activeLaneName()}.`
                      : snap()?.message || "Select a project with goal runs or start one via front goal start."}
                  </span>
                  <div style={{ display: "flex", gap: "6px", "flex-wrap": "wrap", "margin-top": "2px" }}>
                    <Show when={filteredOutPending()}>
                      <props.ui.Button
                        size="small"
                        variant="contrast"
                        onClick={() => {
                          setStatusFilter("all");
                          void refreshWatch({ force: true });
                        }}
                      >
                        Show Pending ({lanePending()})
                      </props.ui.Button>
                    </Show>
                    <Show when={totalJobs() > 0}>
                      <props.ui.Button
                        size="small"
                        variant="ghost"
                        onClick={() => setViewTab("jobs")}
                      >
                        Open Jobs & Rounds ({totalJobs()})
                      </props.ui.Button>
                    </Show>
                    <For each={otherGoalLanes()}>
                      {(gl) => (
                        <props.ui.Button
                          size="small"
                          variant="neutral"
                          onClick={() => {
                            abortArtifactsInFlight();
                            abortNotebookInFlight();
                            artifactListSeq += 1;
                            artifactReadSeq += 1;
                            notebookListSeq += 1;
                            notebookReadSeq += 1;
                            setSelectedLane(gl.name);
                            setSelectedGoalId("");
                            setFetchedDetail(null);
                            setArtifactsList(null);
                            setArtifactWorkItem("");
                            setSelectedArtifactPath("");
                            setArtifactContent(null);
                            setArtifactReading(false);
                            setArtifactLane(gl.name);
                            setNotebookLane(gl.name);
                            setSelectedNotebookId("");
                            setNotebookDetail(null);
                            setNotebookList(null);
                            setStagingNotice(null);
                            setSnapshot(null);
                            void refreshWatch({ force: true });
                          }}
                        >
                          Open project {gl.name} ({gl.goalCount} goals)
                        </props.ui.Button>
                      )}
                    </For>
                  </div>
                </div>
              );
            })()}
          >
            {(g) => (
              <>
                <div style={cardStyle}>
                  <div style={{ display: "flex", "justify-content": "space-between", "align-items": "center", gap: "6px" }}>
                    <div style={{ display: "flex", "align-items": "center", gap: "6px", "flex-wrap": "wrap" }}>
                      <strong style={{ "font-family": "monospace" }}>{g().goalId}</strong>
                      <span style={phaseBadgeStyle(g().phase)}>{g().phase}</span>
                      <Show when={g().stopped}>
                        <span style={phaseBadgeStyle("stopped")}>STOP</span>
                      </Show>
                    </div>
                    <div style={{ display: "flex", gap: "4px" }}>
                      <Show when={!isTerminalPhase(g().phase) && !g().stopped}>
                        <button
                          type="button"
                          disabled={actionBusy()}
                          onClick={() =>
                            void runAction(`STOP ${g().goalId}`, (signal) =>
                              props.bridge.controlGoal(
                                {
                                  serverId: props.serverId,
                                  lane: snap()?.selectedLane || selectedLane(),
                                  goalId: g().goalId,
                                  action: "stop",
                                },
                                { signal },
                              ),
                            )
                          }
                          style={{
                            padding: "2px 8px",
                            "border-radius": "4px",
                            "font-size": "11px",
                            "font-weight": 700,
                            border: "1px solid rgba(220,38,38,0.6)",
                            background: "rgba(220,38,38,0.16)",
                            color: "#dc2626",
                            cursor: "pointer",
                          }}
                        >
                          STOP
                        </button>
                      </Show>
                      <Show when={!isTerminalPhase(g().phase) && !g().stopped && !g().pending}>
                        <props.ui.Button
                          size="small"
                          variant="ghost"
                          busy={actionBusy()}
                          onClick={() =>
                            void runAction(`Resume ${g().goalId}`, (signal) =>
                              props.bridge.controlGoal(
                                {
                                  serverId: props.serverId,
                                  lane: snap()?.selectedLane || selectedLane(),
                                  goalId: g().goalId,
                                  action: "resume",
                                },
                                { signal },
                              ),
                            )
                          }
                        >
                          Resume
                        </props.ui.Button>
                      </Show>
                    </div>
                  </div>

                  <Show when={g().goalText}>
                    <div style={{ "font-size": "11.5px", opacity: 0.92 }}>{g().goalText}</div>
                  </Show>

                  <div style={{ display: "flex", "flex-wrap": "wrap", gap: "8px", "font-size": "11px", opacity: 0.9 }}>
                    <span>
                      <strong>Round:</strong> {g().round} / {g().budgetCaps.maxRounds}
                    </span>
                    <Show when={g().metric}>
                      {(m) => (
                        <span>
                          <strong>{m().name}:</strong> {m().value ?? "—"} (target {m().target ?? "—"} {m().direction})
                        </span>
                      )}
                    </Show>
                    <span>
                      <strong>Best:</strong> {g().bestScore ?? "—"}
                      {g().bestRound !== null ? ` (@R${g().bestRound})` : ""}
                      {g().filesAtBest ? " · files at best" : ""}
                    </span>
                  </div>

                  <div style={{ display: "flex", "flex-direction": "column", gap: "5px", "margin-top": "2px" }}>
                    <BudgetBar
                      label="Rounds"
                      used={g().round}
                      cap={g().budgetCaps.maxRounds}
                      formatted={`${g().round} / ${g().budgetCaps.maxRounds}`}
                    />
                    <BudgetBar
                      label="Tokens"
                      used={g().budgetUsed.tokens}
                      cap={g().budgetCaps.maxTokens}
                      formatted={`${g().budgetUsed.tokens.toLocaleString()} / ${g().budgetCaps.maxTokens.toLocaleString()}`}
                    />
                    <BudgetBar
                      label="Cost"
                      used={g().budgetUsed.costUsd}
                      cap={g().budgetCaps.maxCostUsd}
                      formatted={`$${g().budgetUsed.costUsd.toFixed(3)} / $${g().budgetCaps.maxCostUsd.toFixed(2)}`}
                    />
                    <BudgetBar
                      label="Wall (min)"
                      used={g().budgetUsed.wallMinutes}
                      cap={g().budgetCaps.maxWallMinutes}
                      formatted={`${g().budgetUsed.wallMinutes.toFixed(1)} / ${g().budgetCaps.maxWallMinutes}`}
                    />
                    <BudgetBar
                      label="Jobs"
                      used={g().budgetUsed.jobs}
                      cap={g().budgetCaps.maxJobs}
                      formatted={`${g().budgetUsed.jobs} / ${g().budgetCaps.maxJobs}`}
                    />
                  </div>

                  <div style={{ "font-size": "10.5px", opacity: 0.78, display: "flex", gap: "8px", "flex-wrap": "wrap" }}>
                    <span>No-progress: {g().counters.noProgressRounds}/{g().killCaps.noProgressRounds}</span>
                    <span>Repeated-fail: {g().counters.repeatedFailures}/{g().killCaps.repeatedFailures}</span>
                    <span>Goal-test-fail: {g().counters.goalTestFailures}/{g().killCaps.goalTestFailures}</span>
                  </div>
                </div>

                {/* Driver & Goal-Test Logs */}
                <div style={cardStyle}>
                  <div style={{ display: "flex", "justify-content": "space-between", "align-items": "center" }}>
                    <strong style={{ "font-size": "11.5px" }}>Log Tail</strong>
                    <div style={{ display: "flex", gap: "4px" }}>
                      <button
                        type="button"
                        onClick={() => setLogSource("driver")}
                        style={{
                          padding: "1px 6px",
                          "font-size": "10.5px",
                          "border-radius": "4px",
                          border: "1px solid var(--border-weak-base, rgba(128,128,128,0.35))",
                          background: logSource() === "driver" ? "rgba(128,128,128,0.2)" : "transparent",
                          color: "inherit",
                          cursor: "pointer",
                        }}
                      >
                        driver.log
                      </button>
                      <button
                        type="button"
                        onClick={() => setLogSource("test")}
                        style={{
                          padding: "1px 6px",
                          "font-size": "10.5px",
                          "border-radius": "4px",
                          border: "1px solid var(--border-weak-base, rgba(128,128,128,0.35))",
                          background: logSource() === "test" ? "rgba(128,128,128,0.2)" : "transparent",
                          color: "inherit",
                          cursor: "pointer",
                        }}
                      >
                        goal-test
                      </button>
                    </div>
                  </div>
                  <pre style={monoPreStyle}>
                    {logSource() === "driver"
                      ? g().driverLogTail || "(driver.log empty or not created yet)"
                      : g().testLogTail || "(no goal-test stdout/stderr logs yet)"}
                  </pre>
                </div>
              </>
            )}
          </Show>
        </Show>
        </Show>
      </Show>

      {/* TAB 2: JOBS & ROUNDS */}
      <Show when={viewTab() === "jobs"}>
        <div style={cardStyle}>
          <div style={{ display: "flex", "justify-content": "space-between", "align-items": "center", gap: "6px" }}>
            <strong>Change Jobs ({snap()?.jobs.length ?? 0} / {snap()?.totalJobs ?? 0})</strong>
            <select
              aria-label="Job status filter"
              value={statusFilter()}
              onChange={(e: Event) => {
                setStatusFilter((e.target as HTMLSelectElement).value as JobStatusFilter);
                void refreshWatch({ force: true });
              }}
              style={{
                padding: "2px 6px",
                "font-size": "11px",
                "border-radius": "4px",
                border: "1px solid var(--border-weak-base, rgba(128,128,128,0.35))",
                background: "transparent",
                color: "inherit",
              }}
            >
              <option value="all">All statuses</option>
              <option value="pending">Pending approval</option>
              <option value="active">Queued / Running</option>
              <option value="completed">Completed</option>
              <option value="ended_error">Stopped / Failed</option>
            </select>
          </div>

          <Show
            when={(snap()?.jobs.length ?? 0) > 0}
            fallback={<div style={{ "font-size": "11px", opacity: 0.75 }}>No jobs matching filter.</div>}
          >
            <div style={{ display: "flex", "flex-direction": "column", gap: "6px" }}>
              <For each={snap()?.jobs ?? []}>
                {(j) => {
                  const lane = snap()?.selectedLane || selectedLane();
                  return (
                    <div
                      style={{
                        padding: "6px 8px",
                        "border-radius": "4px",
                        border: "1px solid var(--border-weak-base, rgba(128,128,128,0.22))",
                        display: "flex",
                        "flex-direction": "column",
                        gap: "4px",
                        "font-size": "11px",
                      }}
                    >
                      <div style={{ display: "flex", "justify-content": "space-between", "align-items": "center", gap: "6px" }}>
                        <span style={{ "font-family": "monospace", "font-weight": 600 }}>
                          {j.workItemId} · {j.protocol}
                        </span>
                        <span style={phaseBadgeStyle(j.outcome || j.state)}>{j.outcome || j.state}</span>
                      </div>
                      <Show when={j.targets.length > 0}>
                        <div style={{ opacity: 0.85, "font-family": "monospace" }}>{j.targets.join(", ")}</div>
                      </Show>
                      <Show when={j.goalId}>
                        <div style={{ opacity: 0.85, "font-size": "10.5px" }}>
                          Goal: <span style={{ "font-family": "monospace" }}>{j.goalId}</span>
                        </div>
                      </Show>
                      <div style={{ display: "flex", gap: "6px", "flex-wrap": "wrap", "align-items": "center" }}>
                        <Show when={j.goalId}>
                          <props.ui.Button
                            size="small"
                            variant={j.pendingNonce ? "contrast" : "neutral"}
                            onClick={() => {
                              setSelectedGoalId(j.goalId || "");
                              setViewTab("watch");
                              void refreshWatch({ force: true });
                            }}
                          >
                            {j.pendingNonce ? "Review in Watch ->" : "Inspect Goal ->"}
                          </props.ui.Button>
                        </Show>
                        <Show when={!j.goalId && j.pendingNonce}>
                          <props.ui.Button
                            size="small"
                            variant="contrast"
                            busy={actionBusy()}
                            onClick={() =>
                              void runAction(`Approve ${j.workItemId}`, (signal) =>
                                props.bridge.approveWorkItem(
                                  {
                                    serverId: props.serverId,
                                    lane,
                                    kind: j.kind,
                                    workItemId: j.workItemId,
                                    nonce: j.pendingNonce || "",
                                  },
                                  { signal },
                                ),
                              )
                            }
                          >
                            Approve (PTY)
                          </props.ui.Button>
                        </Show>
                        <Show when={!j.goalId && j.kind === "change" && j.state === "queued"}>
                          <props.ui.Button
                            size="small"
                            variant="neutral"
                            busy={actionBusy()}
                            onClick={() =>
                              void runAction(`Run ${j.workItemId}`, (signal) =>
                                props.bridge.controlWorkItem(
                                  { serverId: props.serverId, lane, workItemId: j.workItemId, action: "run" },
                                  { signal },
                                ),
                              )
                            }
                          >
                            Run
                          </props.ui.Button>
                        </Show>
                        <Show when={!j.goalId && j.kind === "change" && (j.state === "candidate" || j.state === "pending" || j.state === "waiting_human" || j.state === "queued" || j.state === "running")}>
                          <props.ui.Button
                            size="small"
                            variant="ghost"
                            busy={actionBusy()}
                            onClick={() =>
                              void runAction(`Cancel ${j.workItemId}`, (signal) =>
                                props.bridge.controlWorkItem(
                                  { serverId: props.serverId, lane, workItemId: j.workItemId, action: "stop" },
                                  { signal },
                                ),
                              )
                            }
                          >
                            Cancel
                          </props.ui.Button>
                        </Show>
                        <Show when={j.kind === "change"}>
                          <props.ui.Button
                            size="small"
                            variant="ghost"
                            busy={actionBusy()}
                            onClick={() =>
                              void runAction(
                                `Fetch ${j.workItemId}`,
                                (signal) =>
                                  props.bridge.controlWorkItem(
                                    { serverId: props.serverId, lane, workItemId: j.workItemId, action: "fetch" },
                                    { signal },
                                  ),
                                (res) =>
                                  setFetchedDetail({
                                    workItemId: j.workItemId,
                                    json: res.payloadJson || j.logTail || "(no receipt)",
                                  }),
                              )
                            }
                          >
                            Fetch
                          </props.ui.Button>
                        </Show>
                        <props.ui.Button
                          size="small"
                          variant="ghost"
                          onClick={() => {
                            setArtifactWorkItem(j.workItemId);
                            setArtifactLane(lane);
                            setSelectedArtifactPath("");
                            setArtifactContent(null);
                            setViewTab("artifacts");
                            void refreshArtifacts({ lane, workItemId: j.workItemId, force: true });
                          }}
                        >
                          Artifacts -&gt;
                        </props.ui.Button>
                      </div>
                      <Show when={fetchedDetail()?.workItemId === j.workItemId}>
                        <pre style={monoPreStyle}>{fetchedDetail()?.json}</pre>
                        <Show when={j.patchPreview}>
                          <pre style={monoPreStyle}>{j.patchPreview}</pre>
                        </Show>
                        <Show when={j.logTail}>
                          <pre style={monoPreStyle}>{j.logTail}</pre>
                        </Show>
                      </Show>
                    </div>
                  );
                }}
              </For>
            </div>
          </Show>
        </div>

        <Show when={goal()}>
          {(g) => (
            <>
              <div style={cardStyle}>
                <strong>Rounds History ({g().rounds.length})</strong>
                <Show
                  when={g().rounds.length > 0}
                  fallback={<div style={{ "font-size": "11px", opacity: 0.75 }}>No recorded rounds yet.</div>}
                >
                  <div style={{ display: "flex", "flex-direction": "column", gap: "4px" }}>
                    <For each={g().rounds}>
                      {(r) => (
                        <div
                          style={{
                            padding: "5px 7px",
                            "border-radius": "4px",
                            border: "1px solid var(--border-weak-base, rgba(128,128,128,0.22))",
                            "font-size": "11px",
                            display: "flex",
                            "flex-direction": "column",
                            gap: "2px",
                          }}
                        >
                          <div style={{ display: "flex", "justify-content": "space-between", "align-items": "center" }}>
                            <strong>Round {r.round}</strong>
                            <span style={phaseBadgeStyle(r.kill ? "killed" : r.decision || "continue")}>
                              {r.kill ? `kill: ${r.kill}` : r.decision || "recorded"}
                            </span>
                          </div>
                          <div style={{ opacity: 0.88 }}>
                            Score: {r.metricValue ?? "—"} (exit {r.goalTestExit ?? "—"}) · Tokens {r.tokens.toLocaleString()} · Jobs {r.jobs}
                          </div>
                          <Show when={r.make || r.apply || r.rollback}>
                            <div style={{ "font-family": "monospace", "font-size": "10.5px", opacity: 0.8 }}>
                              {r.make ? `make:${r.make.workItem}(${r.make.outcome})` : ""}
                              {r.apply ? ` apply:${r.apply.workItem}(${r.apply.outcome})` : ""}
                              {r.rollback ? ` rb:${r.rollback.workItem}(${r.rollback.outcome})` : ""}
                            </div>
                          </Show>
                        </div>
                      )}
                    </For>
                  </div>
                </Show>
              </div>

              <Show when={g().killLedger.length > 0}>
                <div style={{ ...cardStyle, border: "1px solid rgba(220, 38, 38, 0.45)" }}>
                  <strong style={{ color: "#dc2626" }}>Kill Ledger ({g().killLedger.length})</strong>
                  <For each={g().killLedger}>
                    {(k) => (
                      <div style={{ "font-size": "11px" }}>
                        <strong>R{k.round} · {k.rule}:</strong> {k.condition} ({k.evidence})
                      </div>
                    )}
                  </For>
                </div>
              </Show>
            </>
          )}
        </Show>
      </Show>

      {/* TAB 3: ARTIFACTS (D3 isolated viewer + 3Dmol) */}
      <Show when={viewTab() === "artifacts"}>
        {(() => {
          const filteredArtifacts = createMemo(() => {
            const items = artifactsList()?.artifacts ?? [];
            const cat = artifactCategory();
            const wi = artifactWorkItem().trim().toLowerCase();
            const q = artifactQuery().trim().toLowerCase();
            return items.filter((item) => {
              if (cat !== "all" && item.category !== cat) return false;
              if (wi && !item.relPath.toLowerCase().includes(wi) && !item.runId.toLowerCase().includes(wi)) {
                return false;
              }
              if (q && !item.name.toLowerCase().includes(q) && !item.relPath.toLowerCase().includes(q)) {
                return false;
              }
              return true;
            });
          });

          const doc = () => artifactContent();
          // D6: interactive viewer state (picks/measurements from the sandboxed
          // iframe) and declarative commands from magnolia_view_structure.
          const [molEvents, setMolEvents] = createSignal<readonly MolViewEvent[]>(
            savedViewerState()?.events ?? [],
          );
          const [molOverlays, setMolOverlays] = createSignal<readonly MolViewCommand[]>(
            savedViewerState()?.overlays ?? [],
          );
          // Incremented when the artifact's saved state is loaded. The srcdoc
          // memo reads it so a switch rebuilds with the NEW overlays even when
          // style/color are unchanged; measurements do not bump it.
          const [molViewerEpoch, setMolViewerEpoch] = createSignal(0);
          let molFrame: HTMLIFrameElement | undefined;
          let molPollInFlight = false;

          const currentViewerState = (): MolViewerState => ({
            styleMode: molStyle(),
            colorScheme: molColor(),
            overlays: molOverlays(),
            events: molEvents(),
          });

          const saveViewerState = (patch: Partial<MolViewerState>) => {
            const map = props.molViewerStates;
            if (!map || !selectedArtifactPath()) return;
            const key = selectedArtifactKey();
            const prev = map.get(key) ?? currentViewerState();
            map.set(key, { ...prev, ...patch });
          };

          // Remove one chip (and its drawing) without clearing the rest.
          const removeMolEvent = (index: number) => {
            const ev = molEvents()[index];
            if (!ev) return;
            const pickIndex = ev.type === "pick" ? ev.atom.index : -1;
            // For a pick, remove every duplicate chip for the same atom.
            const nextEvents = molEvents().filter(
              (e, i) =>
                i !== index &&
                !(
                  ev.type === "pick" &&
                  e.type === "pick" &&
                  e.atom.index === pickIndex
                ),
            );
            const nextOverlays = [...molOverlays()];
            const removeLast = (pred: (c: MolViewCommand) => boolean) => {
              for (let i = nextOverlays.length - 1; i >= 0; i -= 1) {
                if (pred(nextOverlays[i])) {
                  nextOverlays.splice(i, 1);
                  return;
                }
              }
            };
            if (ev.type === "measurement") {
              removeLast(
                (c) =>
                  c.kind === "measure" &&
                  c.mode === ev.mode &&
                  c.value === ev.value &&
                  c.unit === ev.unit &&
                  c.atoms.length === ev.atoms.length &&
                  c.atoms.every((a, i) => a.index === ev.atoms[i].index),
              );
            } else if (ev.type === "vicinity") {
              removeLast(
                (c) =>
                  c.kind === "vicinity" &&
                  c.vicinity.resi === ev.vicinity.resi &&
                  c.vicinity.chain === ev.vicinity.chain &&
                  c.vicinity.radius === ev.vicinity.radius,
              );
            } else if (ev.type === "pick") {
              // Remove every stored select for this atom, including duplicates
              // saved before picking became a toggle.
              for (let i = nextOverlays.length - 1; i >= 0; i -= 1) {
                const c = nextOverlays[i];
                if (c.kind === "select" && c.atom.index === ev.atom.index) {
                  nextOverlays.splice(i, 1);
                }
              }
            }
            setMolEvents(nextEvents);
            setMolOverlays(nextOverlays);
            saveViewerState({ events: nextEvents, overlays: nextOverlays });
            if (ev.type === "pick") {
              // Remove the atom's label/highlight in place (no black flash).
              molFrame?.contentWindow?.postMessage(
                {
                  source: "magnolia.mol.host",
                  command: { kind: "deselect", atom: ev.atom },
                },
                "*",
              );
            } else {
              // Measurements/vicinities have no per-shape remove command;
              // rebuild from the remaining overlays.
              setMolViewerEpoch((n) => n + 1);
            }
          };

          const molEventLabel = (ev: MolViewEvent): string => {
            if (ev.type === "measurement") return measurementLabel(ev);
            if (ev.type === "vicinity") return vicinityLabel(ev);
            if (ev.type === "pick") {
              return `Picked ${atomRefName(ev.atom)}`;
            }
            return "Cleared measurements and labels";
          };

          const onMolMessage = (ev: MessageEvent) => {
            if (!molFrame || ev.source !== molFrame.contentWindow) return;
            const parsed = validateMolViewEvent(ev.data);
            if (!parsed) return;
            // Persist the chip and the replayable overlay (select/measure/vicinity).
            const before = molEvents().length;
            const next = applyMolViewerEvent(currentViewerState(), parsed);
            setMolEvents(next.events);
            setMolOverlays(next.overlays);
            saveViewerState({ events: next.events, overlays: next.overlays });
            if (parsed.type === "pick" && next.events.length < before) {
              // Second click on the same atom: remove its label/highlight in
              // place; no viewer reload, so the frame does not flash black.
              molFrame?.contentWindow?.postMessage(
                {
                  source: "magnolia.mol.host",
                  command: { kind: "deselect", atom: parsed.atom },
                },
                "*",
              );
            }
          };
          window.addEventListener("message", onMolMessage);

          createEffect(() => {
            // Load the persisted state when another artifact (or lane) opens.
            // The map itself is not reactive; the path/lane signals are.
            // With no saved state, keep the old format-aware defaults.
            const rel = selectedArtifactPath();
            const state = savedViewerState();
            if (state) {
              setMolStyle(state.styleMode);
              setMolColor(state.colorScheme);
              setMolOverlays(state.overlays);
              setMolEvents(state.events);
              setMolViewerEpoch((n) => n + 1);
              return;
            }
            const small = ["sdf", "mol", "mol2", "xyz"].includes(inferMolFormat(rel));
            const style: MolStyleMode = small ? "ball_stick" : "cartoon";
            const color: MolColorScheme = small ? "element" : "chain";
            setMolStyle(style);
            setMolColor(color);
            setMolOverlays([]);
            setMolEvents([]);
            setMolViewerEpoch((n) => n + 1);
            if (rel) {
              props.molViewerStates?.set(selectedArtifactKey(), {
                ...emptyMolViewerState(),
                styleMode: style,
                colorScheme: color,
              });
            }
          });

          const molCommandTimer = setInterval(() => {
            if (molPollInFlight) return;
            if (typeof props.bridge.pollMolViewCommands !== "function") return;
            molPollInFlight = true;
            void props.bridge
              .pollMolViewCommands({ serverId: props.serverId })
              .then((res) => {
                for (const raw of res.commands) {
                  const cmd = validateMolViewCommand(raw);
                  if (!cmd) continue;
                  const next = applyMolViewerCommand(currentViewerState(), cmd);
                  setMolOverlays(next.overlays);
                  if (cmd.kind === "style") {
                    // Style changes need a rebuild (3Dmol style is not patched
                    // in place); every other command goes to the live iframe,
                    // so vicinity/clear no longer reload WebGL or re-emit chips.
                    setMolStyle(next.styleMode);
                    setMolColor(next.colorScheme);
                  } else {
                    molFrame?.contentWindow?.postMessage(
                      { source: "magnolia.mol.host", command: cmd },
                      "*",
                    );
                  }
                  saveViewerState({
                    overlays: next.overlays,
                    styleMode: next.styleMode,
                    colorScheme: next.colorScheme,
                  });
                }
              })
              .catch(() => {})
              .finally(() => {
                molPollInFlight = false;
              });
          }, 1500);

          onCleanup(() => {
            window.removeEventListener("message", onMolMessage);
            clearInterval(molCommandTimer);
          });

          const molSrcDoc = createMemo(() => {
            molViewerEpoch(); // rebuild after the artifact's saved state loads
            const currentDoc = doc();
            const script3dmol = molScript();
            if (!currentDoc || !currentDoc.ok || !script3dmol || !isStructureArtifact(currentDoc.ext, currentDoc.category)) {
              return "";
            }
            return buildSandboxedMolHtml({
              script3dmol,
              structureText: currentDoc.content,
              format: inferMolFormat(currentDoc.ext || currentDoc.relPath),
              label: currentDoc.name,
              styleMode: molStyle(),
              colorScheme: molColor(),
              // Read untracked: adding an overlay must not rebuild the iframe.
              // A rebuild for style/tab/remount still replays the current list.
              initialCommands: untrack(() => molOverlays()),
            });
          });

          const molUnavailableReason = createMemo((): string => {
            const currentDoc = doc();
            if (artifactReading()) return "Reading artifact…";
            if (!currentDoc) return "No artifact selected.";
            if (!currentDoc.ok) return currentDoc.message || "This artifact could not be read.";
            if (!molScript()) return molScriptError() || "Loading bundled 3Dmol viewer…";
            if (!isStructureArtifact(currentDoc.ext, currentDoc.category)) {
              return `Not a structure file (${currentDoc.ext || "unknown"}). The 3D viewer supports .pdb, .cif, .sdf, .mol2 and .xyz.`;
            }
            return "Building the 3D viewer…";
          });

          // Watch the iframe load event: a blank viewer must say why.
          const [molReloadToken, setMolReloadToken] = createSignal(0);
          const [molFrameStatus, setMolFrameStatus] = createSignal<
            "loading" | "loaded" | "timeout"
          >("loading");
          let molLoadTimer: ReturnType<typeof setTimeout> | undefined;
          const molSrcDocForFrame = createMemo(() => {
            const html = molSrcDoc();
            const token = molReloadToken();
            const epoch = molViewerEpoch();
            // The epoch is part of the key even when the overlays did not
            // change: removing an old pick (a chip with no stored select) must
            // still replace the iframe, or its label stays on screen.
            return html ? `${html}\n<!-- reload ${token} epoch ${epoch} -->` : html;
          });
          createEffect(() => {
            const html = molSrcDoc();
            if (!html) return;
            setMolFrameStatus("loading");
            if (molLoadTimer) clearTimeout(molLoadTimer);
            molLoadTimer = setTimeout(() => {
              setMolFrameStatus((s) => (s === "loaded" ? s : "timeout"));
            }, 6000);
          });
          onCleanup(() => {
            if (molLoadTimer) clearTimeout(molLoadTimer);
          });

          const parsedTable = createMemo(() => {
            const currentDoc = doc();
            if (!currentDoc || !currentDoc.ok || currentDoc.category !== "table") return null;
            const delim = currentDoc.ext === ".tsv" ? "\t" : ",";
            return parseDelimitedTable(currentDoc.content, delim, 200);
          });

          const formattedDataText = createMemo(() => {
            const currentDoc = doc();
            if (!currentDoc || !currentDoc.ok) return "";
            if (currentDoc.ext === ".json" && !currentDoc.truncated) {
              try {
                return JSON.stringify(JSON.parse(currentDoc.content), null, 2);
              } catch {
                return currentDoc.content;
              }
            }
            return currentDoc.content;
          });

          const categories: ReadonlyArray<{ readonly id: "all" | ArtifactCategory; readonly label: string }> = [
            { id: "all", label: "All" },
            { id: "structure", label: "3D" },
            { id: "report", label: "Reports" },
            { id: "table", label: "Tables" },
            { id: "image", label: "Images" },
            { id: "patch", label: "Patches" },
            { id: "log", label: "Logs" },
          ];

          const artifactScopeChoices = createMemo(() => projectChoices());

          return (
            <>
              <div style={cardStyle}>
                <div style={{ display: "flex", "justify-content": "space-between", "align-items": "center", gap: "6px", "flex-wrap": "wrap" }}>
                  <div style={{ display: "flex", "align-items": "center", gap: "6px", "flex-wrap": "wrap" }}>
                    <strong>
                      Artifacts ({filteredArtifacts().length}
                      {artifactsList() ? ` / ${artifactsList()!.artifacts.length}` : ""})
                    </strong>
                    <select
                      aria-label="Artifacts scope"
                      value={artifactLane()}
                      onChange={(e: Event) => {
                        const next = (e.target as HTMLSelectElement).value;
                        abortArtifactsInFlight();
                        artifactListSeq += 1;
                        artifactReadSeq += 1;
                        setArtifactLane(next);
                        setArtifactWorkItem("");
                        setSelectedArtifactPath("");
                        setArtifactContent(null);
                        setArtifactReading(false);
                        void refreshArtifacts({ lane: next, workItemId: "", force: true });
                      }}
                      style={{
                        padding: "2px 6px",
                        "font-size": "11px",
                        "border-radius": "4px",
                        border: "1px solid var(--border-weak-base, rgba(128,128,128,0.35))",
                        background: "transparent",
                        color: "inherit",
                      }}
                    >
                      <For each={artifactScopeChoices()}>
                        {(sc) => (
                          <option value={sc} selected={sc === artifactLane()}>
                            {sc}
                          </option>
                        )}
                      </For>
                    </select>
                  </div>
                  <div style={{ display: "flex", gap: "6px", "align-items": "center" }}>
                    <Show when={artifactWorkItem()}>
                      <button
                        type="button"
                        onClick={() => {
                          setArtifactWorkItem("");
                          void refreshArtifacts({ workItemId: "", force: true });
                        }}
                        style={{
                          padding: "2px 6px",
                          "font-size": "10.5px",
                          "border-radius": "9999px",
                          border: "1px solid rgba(37,99,235,0.45)",
                          background: "rgba(37,99,235,0.12)",
                          color: "inherit",
                          cursor: "pointer",
                        }}
                        title="Clear run filter"
                      >
                        run: {artifactWorkItem()} ×
                      </button>
                    </Show>
                    <button
                      type="button"
                      style={sizeBtnStyle}
                      title="Decrease artifact list height"
                      disabled={artifactListCollapsed()}
                      onClick={() => setArtifactListHeight((h) => clampPx(h - 60, 72, 560))}
                    >
                      −
                    </button>
                    <button
                      type="button"
                      style={sizeBtnStyle}
                      title="Increase artifact list height"
                      disabled={artifactListCollapsed()}
                      onClick={() => setArtifactListHeight((h) => clampPx(h + 60, 72, 560))}
                    >
                      +
                    </button>
                    <button
                      type="button"
                      style={sizeBtnStyle}
                      title={artifactListCollapsed() ? "Expand artifact list" : "Collapse artifact list"}
                      onClick={() => setArtifactListCollapsed((c) => !c)}
                    >
                      {artifactListCollapsed() ? "Show" : "Hide"}
                    </button>
                    <RefreshIconButton
                      ui={props.ui}
                      title="Refresh artifacts"
                      spinning={artifactsLoading()}
                      onClick={() => void refreshArtifacts({ force: true })}
                    />
                  </div>
                </div>

                <div style={{ display: "flex", gap: "4px", "flex-wrap": "wrap" }}>
                  <For each={categories}>
                    {(c) => (
                      <button
                        type="button"
                        onClick={() => setArtifactCategory(c.id)}
                        style={{
                          padding: "2px 7px",
                          "border-radius": "9999px",
                          "font-size": "10.5px",
                          border:
                            artifactCategory() === c.id
                              ? "1px solid var(--border-strong-base, rgba(128,128,128,0.6))"
                              : "1px solid var(--border-weak-base, rgba(128,128,128,0.28))",
                          background: artifactCategory() === c.id ? "rgba(128,128,128,0.2)" : "transparent",
                          color: "inherit",
                          cursor: "pointer",
                        }}
                      >
                        {c.label}
                      </button>
                    )}
                  </For>
                </div>

                <input
                  type="text"
                  aria-label="Filter artifacts by name or path"
                  placeholder="Filter artifacts (e.g. .pdb, .sdf, report.md, round)…"
                  value={artifactQuery()}
                  onInput={(e: Event) => setArtifactQuery((e.target as HTMLInputElement).value)}
                  style={{
                    padding: "4px 7px",
                    "font-size": "11px",
                    "border-radius": "4px",
                    border: "1px solid var(--border-weak-base, rgba(128,128,128,0.35))",
                    background: "transparent",
                    color: "inherit",
                  }}
                />

                <Show when={artifactsError()}>
                  <div style={{ "font-size": "11px", color: "#dc2626" }}>{artifactsError()}</div>
                </Show>

                <Show when={!artifactListCollapsed()}>
                  <Show
                    when={filteredArtifacts().length > 0}
                    fallback={
                      <div style={{ "font-size": "11px", opacity: 0.75 }}>
                        {artifactsLoading()
                          ? "Scanning project artifacts…"
                          : "No artifacts matching the current project / filter."}
                      </div>
                    }
                  >
                    <div
                      style={{
                        display: "flex",
                        "flex-direction": "column",
                        gap: "4px",
                        height: `${artifactListHeight()}px`,
                        overflow: "auto",
                      }}
                    >
                      <For each={filteredArtifacts()}>
                        {(item) => {
                          const isSelected = () => selectedArtifactPath() === item.relPath;
                          return (
                            <button
                              type="button"
                              onClick={() => void openArtifact(item)}
                              style={{
                                "text-align": "left",
                                padding: "5px 7px",
                                "border-radius": "4px",
                                border: isSelected()
                                  ? "1px solid rgba(37,99,235,0.65)"
                                  : "1px solid var(--border-weak-base, rgba(128,128,128,0.22))",
                                background: isSelected() ? "rgba(37,99,235,0.12)" : "transparent",
                                color: "inherit",
                                cursor: "pointer",
                                display: "flex",
                                "flex-direction": "column",
                                gap: "2px",
                              }}
                            >
                              <div style={{ display: "flex", "justify-content": "space-between", "align-items": "center", gap: "6px" }}>
                                <span style={{ "font-family": "monospace", "font-size": "11px", "font-weight": 600 }}>
                                  {item.name}
                                </span>
                                <span style={{ "font-size": "10px", opacity: 0.78 }}>
                                  {item.category} · {formatBytes(item.sizeBytes)}
                                </span>
                              </div>
                              <span style={{ "font-family": "monospace", "font-size": "10px", opacity: 0.72, "word-break": "break-all" }}>
                                {item.relPath}
                              </span>
                            </button>
                          );
                        }}
                      </For>
                    </div>
                    <div
                      role="separator"
                      aria-label="Resize artifact list"
                      title="Drag to resize artifact list height"
                      style={dragHandleStyle}
                      onMouseDown={(e: MouseEvent) =>
                        startVerticalDrag(e, artifactListHeight(), 72, 560, setArtifactListHeight)
                      }
                    >
                      <span style={{ width: "36px", height: "3px", "border-radius": "9999px", background: "rgba(128,128,128,0.45)" }} />
                    </div>
                  </Show>
                </Show>
              </div>

              <Show when={selectedArtifactPath()}>
                <div style={cardStyle}>
                  <div style={{ display: "flex", "justify-content": "space-between", "align-items": "center", gap: "6px", "flex-wrap": "wrap" }}>
                    <div style={{ display: "flex", "flex-direction": "column", gap: "1px" }}>
                      <strong style={{ "font-family": "monospace", "font-size": "11.5px" }}>
                        {doc()?.name || selectedArtifactPath()}
                      </strong>
                      <span style={{ "font-size": "10px", opacity: 0.72, "font-family": "monospace" }}>
                        {doc()?.message || (artifactReading() ? "Reading artifact…" : "")}
                      </span>
                    </div>
                    <div style={{ display: "flex", gap: "4px", "align-items": "center", "flex-wrap": "wrap" }}>
                      <Show when={typeof props.attachChatNote === "function"}>
                        <button
                          type="button"
                          aria-label="Add artifact to chat context"
                          title="Attach this file to the chat as a context chip, so the model knows which file you mean"
                          onClick={addArtifactToChat}
                          style={{
                            padding: "2px 7px",
                            "border-radius": "4px",
                            "font-size": "10.5px",
                            border: "1px solid rgba(37,99,235,0.55)",
                            background: "rgba(37,99,235,0.12)",
                            color: "inherit",
                            cursor: "pointer",
                          }}
                        >
                          + Chat Context
                        </button>
                      </Show>
                      <Show when={typeof props.insertChatText === "function"}>
                        <button
                          type="button"
                          aria-label="Insert artifact path into chat"
                          title="Insert this file's absolute path into the chat prompt at the cursor"
                          onClick={insertArtifactPath}
                          style={sizeBtnStyle}
                        >
                          Insert Path
                        </button>
                      </Show>
                      <button
                        type="button"
                        style={sizeBtnStyle}
                        title="Shrink file view"
                        onClick={() => setArtifactViewerHeight((h) => clampPx(h - 80, 180, 900))}
                      >
                        −
                      </button>
                      <span style={{ "font-size": "10px", opacity: 0.7, "font-family": "monospace" }}>
                        {artifactViewerHeight()}px
                      </span>
                      <button
                        type="button"
                        style={sizeBtnStyle}
                        title="Expand file view"
                        onClick={() => setArtifactViewerHeight((h) => clampPx(h + 80, 180, 900))}
                      >
                        +
                      </button>
                      <Show when={doc()?.ok && doc()?.encoding === "utf8"}>
                        <button
                          type="button"
                          onClick={() => setShowRawArtifact((v) => !v)}
                          style={{
                            padding: "2px 7px",
                            "border-radius": "4px",
                            "font-size": "10.5px",
                            border: "1px solid var(--border-weak-base, rgba(128,128,128,0.35))",
                            background: showRawArtifact() ? "rgba(128,128,128,0.2)" : "transparent",
                            color: "inherit",
                            cursor: "pointer",
                          }}
                        >
                          {showRawArtifact() ? "Rendered" : "Raw Text"}
                        </button>
                      </Show>
                    </div>
                  </div>

                  <Show when={doc() && !doc()!.ok}>
                    <div style={{ "font-size": "11px", color: "#dc2626" }}>{doc()!.message}</div>
                  </Show>

                  <Show when={doc()?.ok ? doc() : null}>
                    {(loadedDoc) => (
                      <>
                        <Show when={loadedDoc().truncated}>
                          <div
                            style={{
                              padding: "4px 7px",
                              "border-radius": "4px",
                              "font-size": "10.5px",
                              border: "1px solid rgba(217,119,6,0.45)",
                              background: "rgba(217,119,6,0.10)",
                              color: "#b45309",
                            }}
                          >
                            Truncated preview (showing initial slice of {formatBytes(loadedDoc().sizeBytes)}).
                          </div>
                        </Show>
                        <Show when={isStructureArtifact(loadedDoc().ext, loadedDoc().category) && !showRawArtifact()}>
                          <div style={{ display: "flex", gap: "6px", "flex-wrap": "wrap", "align-items": "center" }}>
                            <select
                              aria-label="3Dmol representation style"
                              value={molStyle()}
                              onChange={(e: Event) => {
                                const mode = (e.target as HTMLSelectElement).value as MolStyleMode;
                                setMolStyle(mode);
                                saveViewerState({ styleMode: mode });
                              }}
                              style={{
                                padding: "2px 6px",
                                "font-size": "11px",
                                "border-radius": "4px",
                                border: "1px solid var(--border-weak-base, rgba(128,128,128,0.35))",
                                background: "transparent",
                                color: "inherit",
                              }}
                            >
                              <option value="cartoon">Cartoon + Ligands</option>
                              <option value="ball_stick">Ball &amp; Stick</option>
                              <option value="stick">Stick</option>
                              <option value="sphere">Sphere</option>
                              <option value="line">Line</option>
                              <option value="surface">VDW Surface</option>
                            </select>
                            <select
                              aria-label="3Dmol color scheme"
                              value={molColor()}
                              onChange={(e: Event) => {
                                const scheme = (e.target as HTMLSelectElement).value as MolColorScheme;
                                setMolColor(scheme);
                                saveViewerState({ colorScheme: scheme });
                              }}
                              style={{
                                padding: "2px 6px",
                                "font-size": "11px",
                                "border-radius": "4px",
                                border: "1px solid var(--border-weak-base, rgba(128,128,128,0.35))",
                                background: "transparent",
                                color: "inherit",
                              }}
                            >
                              <option value="chain">Color: Chain</option>
                              <option value="spectrum">Color: Spectrum</option>
                              <option value="element">Color: Element</option>
                              <option value="ss">Color: Sec. Structure</option>
                              <option value="bfactor">Color: B-factor / pLDDT</option>
                            </select>
                            <span
                              style={{
                                "margin-left": "auto",
                                "font-size": "10px",
                                color: "#16a34a",
                                "font-weight": 600,
                              }}
                            >
                              Sandboxed 3Dmol · Zero IPC · Zero CDN
                            </span>
                            <span style={{ "font-size": "9.5px", opacity: 0.6, "font-family": "monospace" }}>
                              {GUI_BUILD}
                            </span>
                          </div>
                          <Show
                            when={molSrcDoc()}
                            fallback={
                              <div style={{ "font-size": "11px", color: molScriptError() ? "#dc2626" : "inherit", opacity: 0.85, padding: "4px" }}>
                                {molUnavailableReason()}
                              </div>
                            }
                          >
                            <div style={{ position: "relative" }}>
                              {/* Keyed: every new document gets a NEW iframe element.
                                  Re-navigating one iframe that holds a WebGL context left
                                  OpenCode Desktop (Windows) with a black frame after a
                                  PDB -> SDF switch, while a first load always rendered. */}
                              <Show when={molSrcDocForFrame()} keyed>
                                {(html) => (
                                  <iframe
                                    ref={(el) => {
                                      molFrame = el;
                                    }}
                                    onLoad={() => {
                                      setMolFrameStatus("loaded");
                                      if (molLoadTimer) clearTimeout(molLoadTimer);
                                    }}
                                    sandbox="allow-scripts"
                                    srcdoc={html}
                                    title={`Sandboxed 3D structure viewer: ${loadedDoc().name}`}
                                    style={{
                                      width: "100%",
                                      height: `${artifactViewerHeight()}px`,
                                      border: "1px solid var(--border-weak-base, rgba(128,128,128,0.35))",
                                      "border-radius": "6px",
                                      background: "#11161f",
                                      "pointer-events": draggingResize() ? "none" : "auto",
                                    }}
                                  />
                                )}
                              </Show>
                              <span
                                style={{
                                  position: "absolute",
                                  top: "4px",
                                  right: "6px",
                                  "font-size": "9.5px",
                                  "font-family": "monospace",
                                  padding: "1px 5px",
                                  "border-radius": "4px",
                                  background: "rgba(15,23,42,0.85)",
                                  color: "#e2e8f0",
                                  "pointer-events": "none",
                                }}
                              >
                                {molFrameStatus() === "loaded"
                                  ? `3Dmol ${Math.round(molSrcDoc().length / 1024)} KB`
                                  : molFrameStatus() === "timeout"
                                    ? "3Dmol NOT loaded"
                                    : "3Dmol loading…"}
                              </span>
                            </div>
                          </Show>
                          <Show when={molFrameStatus() === "timeout"}>
                            <div style={{ display: "flex", gap: "6px", "align-items": "center", "margin-top": "4px", "font-size": "11px", color: "#dc2626" }}>
                              <span>
                                The 3D viewer document did not load ({Math.round(molSrcDoc().length / 1024)} KB).
                              </span>
                              <button
                                type="button"
                                onClick={() => setMolReloadToken((n) => n + 1)}
                                style={{
                                  padding: "1px 7px",
                                  "font-size": "10.5px",
                                  "border-radius": "4px",
                                  border: "1px solid rgba(220,38,38,0.5)",
                                  background: "transparent",
                                  color: "inherit",
                                  cursor: "pointer",
                                }}
                              >
                                Retry
                              </button>
                            </div>
                          </Show>
                          <Show when={molFrameStatus() === "loaded"}>
                            <div style={{ "font-size": "10px", opacity: 0.6, "margin-top": "2px" }}>
                              3Dmol document {Math.round(molSrcDoc().length / 1024)} KB ·{" "}
                              {untrack(() => molOverlays().length)} replayed command(s)
                            </div>
                          </Show>
                          <Show when={molEvents().length > 0}>
                            <div style={{ display: "flex", "flex-direction": "column", gap: "3px", "margin-top": "5px", "max-height": "150px", "overflow-y": "auto", "overscroll-behavior": "contain", "padding-right": "4px" }}>
                              <div style={{ "font-size": "10px", opacity: 0.65 }}>
                                Selected / measured ({molEvents().length})
                              </div>
                              <For each={molEvents()}>
                                {(ev, i) => (
                                  <div style={{ display: "flex", "align-items": "center", gap: "6px", "font-size": "11px", "flex-wrap": "wrap" }}>
                                    <span style={{ color: "#fbbf24", "font-family": "monospace" }}>
                                      {molEventLabel(ev)}
                                    </span>
                                    <Show when={props.insertChatText}>
                                      {(insert) => (
                                        <button
                                          type="button"
                                          aria-label="Insert in Chat"
                                          title="Insert this selection or measurement into the chat composer"
                                          onClick={() =>
                                            insert()(molEventChatText(ev, doc()?.name ?? ""))
                                          }
                                          style={{
                                            "font-size": "10.5px",
                                            padding: "1px 7px",
                                            "border-radius": "4px",
                                            border: "1px solid var(--border-weak-base, rgba(128,128,128,0.35))",
                                            background: "transparent",
                                            color: "inherit",
                                            cursor: "pointer",
                                          }}
                                        >
                                          Insert in Chat
                                        </button>
                                      )}
                                    </Show>
                                    <button
                                      type="button"
                                      aria-label="Remove this selection"
                                      title="Remove this selection from the list and the viewer"
                                      onClick={() => removeMolEvent(i())}
                                      style={{
                                        "font-size": "10.5px",
                                        padding: "1px 6px",
                                        "border-radius": "4px",
                                        border: "1px solid rgba(220,38,38,0.45)",
                                        background: "transparent",
                                        color: "#dc2626",
                                        cursor: "pointer",
                                      }}
                                    >
                                      ×
                                    </button>
                                  </div>
                                )}
                              </For>
                            </div>
                          </Show>
                        </Show>

                        <Show when={loadedDoc().category === "image" && !showRawArtifact()}>
                          <div style={{ "text-align": "center", padding: "4px", background: "rgba(0,0,0,0.12)", "border-radius": "6px" }}>
                            <img
                              src={`data:${loadedDoc().mime};base64,${loadedDoc().content}`}
                              alt={loadedDoc().name}
                              style={{ "max-width": "100%", "max-height": `${artifactViewerHeight()}px`, "object-fit": "contain" }}
                            />
                          </div>
                        </Show>

                        <Show when={loadedDoc().category === "table" && !showRawArtifact() && parsedTable()}>
                          {(tbl) => (
                            <div style={{ overflow: "auto", "max-height": `${artifactViewerHeight()}px`, border: "1px solid var(--border-weak-base, rgba(128,128,128,0.25))", "border-radius": "4px" }}>
                              <table style={{ width: "100%", "border-collapse": "collapse", "font-size": "10.5px", "font-family": "monospace" }}>
                                <thead>
                                  <tr>
                                    <For each={tbl().headers}>
                                      {(hCell) => (
                                        <th
                                          style={{
                                            "text-align": "left",
                                            padding: "4px 6px",
                                            "border-bottom": "1px solid var(--border-weak-base, rgba(128,128,128,0.35))",
                                            background: "rgba(128,128,128,0.12)",
                                            "white-space": "nowrap",
                                          }}
                                        >
                                          {hCell}
                                        </th>
                                      )}
                                    </For>
                                  </tr>
                                </thead>
                                <tbody>
                                  <For each={tbl().rows}>
                                    {(rCells) => (
                                      <tr>
                                        <For each={rCells}>
                                          {(cell) => (
                                            <td
                                              style={{
                                                padding: "3px 6px",
                                                "border-bottom": "1px solid var(--border-weak-base, rgba(128,128,128,0.16))",
                                                "white-space": "nowrap",
                                              }}
                                            >
                                              {cell}
                                            </td>
                                          )}
                                        </For>
                                      </tr>
                                    )}
                                  </For>
                                </tbody>
                              </table>
                              <Show when={tbl().truncated}>
                                <div style={{ padding: "4px 6px", "font-size": "10px", opacity: 0.75 }}>
                                  Showing first 200 of {tbl().totalRows} rows.
                                </div>
                              </Show>
                            </div>
                          )}
                        </Show>

                        <Show when={loadedDoc().category === "report" && !showRawArtifact() && props.ui.Markdown}>
                          <div style={{ "max-height": `${artifactViewerHeight()}px`, overflow: "auto", padding: "4px 2px", "font-size": "11.5px" }}>
                            <props.ui.Markdown text={loadedDoc().content} />
                          </div>
                        </Show>

                        <Show
                          when={
                            showRawArtifact() ||
                            loadedDoc().category === "patch" ||
                            loadedDoc().category === "log" ||
                            loadedDoc().category === "data" ||
                            (loadedDoc().category === "report" && !props.ui.Markdown)
                          }
                        >
                          <pre style={{ ...monoPreStyle, "max-height": `${artifactViewerHeight()}px` }}>{formattedDataText()}</pre>
                        </Show>

                        <div
                          role="separator"
                          aria-label="Resize artifact file view"
                          title="Drag to resize file view height"
                          style={dragHandleStyle}
                          onMouseDown={(e: MouseEvent) =>
                            startVerticalDrag(e, artifactViewerHeight(), 180, 900, setArtifactViewerHeight)
                          }
                        >
                          <span style={{ width: "36px", height: "3px", "border-radius": "9999px", background: "rgba(128,128,128,0.45)" }} />
                        </div>
                      </>
                    )}
                  </Show>
                </div>
              </Show>
            </>
          );
        })()}
      </Show>

      {/* TAB 4: NOTEBOOK (D4 3-tier memory browser + Collegium H1 bridge) */}
      <Show when={viewTab() === "notebook"}>
        {(() => {
          const tiers: ReadonlyArray<{ readonly id: MemoryTier; readonly label: string; readonly count: () => number }> = [
            { id: "entries", label: "Project", count: () => notebookList()?.counts.entries ?? 0 },
            { id: "staging", label: "Staging", count: () => notebookList()?.counts.staging ?? 0 },
            { id: "skills", label: "Knowledge", count: () => notebookList()?.counts.skills ?? 0 },
          ];
          // P0: the wire tier stays "skills"; the UI says Knowledge and groups by delivery.
          const tierLabel = () => tiers.find((t) => t.id === notebookTier())?.label ?? notebookTier();
          // Read the LOADED list's tier, not the selected one: during an async
          // tier switch the outgoing rows must not flash Knowledge badges.
          const listIsKnowledge = () => (notebookList()?.tier ?? notebookTier()) === "skills";
          const groupLabel = (group: string) =>
            group === "always-on"
              ? "Always on · every session"
              : group === "on-demand"
                ? "On demand · when the task matches"
                : group === "adopted"
                  ? "Adopted from the lab · agent runs"
                  : "";
          const scopeChoices = createMemo(() => projectChoices());
          const curDoc = () => notebookDetail();

          return (
            <>
              {/* Collegium Observatory & H1 Bridge */}
              <div style={cardStyle}>
                <div style={{ display: "flex", "justify-content": "space-between", "align-items": "center", gap: "6px", "flex-wrap": "wrap" }}>
                  <div style={{ display: "flex", "align-items": "center", gap: "6px" }}>
                    <span
                      style={{
                        width: "8px",
                        height: "8px",
                        "border-radius": "9999px",
                        background: collegiumStatus()?.configured ? "#16a34a" : "#9ca3af",
                        display: "inline-block",
                      }}
                    />
                    <strong>Collegium Hub (H1)</strong>
                    <Show when={collegiumStatus()?.configured}>
                      <span style={{ "font-size": "10.5px", opacity: 0.8, "font-family": "monospace" }}>
                        {collegiumStatus()!.memberId || collegiumStatus()!.profile}
                      </span>
                    </Show>
                  </div>
                  <div style={{ display: "flex", gap: "4px", "align-items": "center", "flex-wrap": "wrap" }}>
                    <Show when={(collegiumStatus()?.profiles.length ?? 0) > 1}>
                      <select
                        aria-label="Collegium profile"
                        value={collegiumProfile()}
                        onChange={(e: Event) => {
                          const p = (e.target as HTMLSelectElement).value;
                          setCollegiumProfile(p);
                          void refreshCollegium(p);
                        }}
                        style={{
                          padding: "2px 5px",
                          "font-size": "10.5px",
                          "border-radius": "4px",
                          border: "1px solid var(--border-weak-base, rgba(128,128,128,0.35))",
                          background: "transparent",
                          color: "inherit",
                        }}
                      >
                        <For each={collegiumStatus()?.profiles ?? []}>
                          {(p) => (
                            <option value={p} selected={p === collegiumProfile()}>
                              {p}
                            </option>
                          )}
                        </For>
                      </select>
                    </Show>
                    <props.ui.Button
                      size="small"
                      variant="neutral"
                      busy={collegiumBusy()}
                      disabled={!collegiumStatus()?.configured}
                      onClick={() => void triggerObservePage("mine")}
                    >
                      Observatory
                    </props.ui.Button>
                    <props.ui.Button
                      size="small"
                      variant="ghost"
                      busy={collegiumBusy()}
                      disabled={!collegiumStatus()?.configured}
                      onClick={() => void triggerObservePage("library")}
                    >
                      Library
                    </props.ui.Button>
                    <RefreshIconButton
                      ui={props.ui}
                      title="Refresh Collegium status"
                      spinning={collegiumBusy()}
                      onClick={() => void refreshCollegium()}
                    />
                  </div>
                </div>

                <div style={{ "font-size": "11px", opacity: 0.8 }}>
                  {collegiumStatus()?.message || "Checking Collegium profile…"}
                </div>

                <Show when={collegiumNotice()}>
                  {(cn) => (
                    <div
                      style={{
                        padding: "5px 7px",
                        "border-radius": "4px",
                        "font-size": "11px",
                        border: cn().ok ? "1px solid rgba(22,163,74,0.45)" : "1px solid rgba(220,38,38,0.45)",
                        background: cn().ok ? "rgba(22,163,74,0.08)" : "rgba(220,38,38,0.08)",
                      }}
                    >
                      <span>{cn().text}</span>
                    </div>
                  )}
                </Show>

                <Show when={(collegiumStatus()?.drafts.length ?? 0) > 0}>
                  <div style={{ display: "flex", "flex-direction": "column", gap: "4px", "margin-top": "2px" }}>
                    <strong style={{ "font-size": "11px" }}>
                      Prepared Drafts ({collegiumStatus()!.drafts.length})
                    </strong>
                    <For each={collegiumStatus()?.drafts ?? []}>
                      {(d) => (
                        <div
                          style={{
                            padding: "5px 7px",
                            "border-radius": "4px",
                            border: "1px solid var(--border-weak-base, rgba(128,128,128,0.25))",
                            display: "flex",
                            "justify-content": "space-between",
                            "align-items": "center",
                            gap: "6px",
                          }}
                        >
                          <div style={{ "font-size": "11px", overflow: "hidden" }}>
                            <div style={{ "font-weight": 600 }}>{d.lesson || d.draftId}</div>
                            <div style={{ "font-size": "10px", opacity: 0.75, "font-family": "monospace" }}>
                              {d.draftId}{d.project ? ` · ${d.project}` : ""}
                            </div>
                          </div>
                          <div style={{ display: "flex", gap: "4px", "flex-shrink": 0 }}>
                            <props.ui.Button
                              size="small"
                              variant="neutral"
                              busy={collegiumBusy()}
                              onClick={() => void runPreviewDraft(d.draftId)}
                            >
                              Preview &amp; Command
                            </props.ui.Button>
                          </div>
                        </div>
                      )}
                    </For>
                  </div>
                </Show>

                <Show when={previewDraft()}>
                  {(pd) => (
                    <div
                      style={{
                        display: "flex",
                        "flex-direction": "column",
                        gap: "5px",
                        padding: "6px 7px",
                        "border-radius": "4px",
                        border: "1px solid var(--border-weak-base, rgba(128,128,128,0.28))",
                      }}
                    >
                      <Show when={pd().lesson || pd().project}>
                        <div style={{ "font-size": "11px" }}>
                          <Show when={pd().lesson}>
                            <strong>{pd().lesson}</strong>
                          </Show>
                          <Show when={pd().project}>
                            <span style={{ opacity: 0.75, "font-family": "monospace", "margin-left": pd().lesson ? "6px" : "0px" }}>
                              ({pd().project})
                            </span>
                          </Show>
                        </div>
                      </Show>
                      <Show when={pd().command}>
                        <div style={{ display: "flex", "align-items": "center", gap: "6px", "flex-wrap": "wrap" }}>
                          <code
                            style={{
                              "font-size": "10.5px",
                              "font-family": "monospace",
                              padding: "2px 5px",
                              "border-radius": "3px",
                              background: "rgba(128,128,128,0.14)",
                              flex: "1 1 auto",
                              "word-break": "break-all",
                            }}
                          >
                            {pd().command}
                          </code>
                          <Show when={typeof props.copyText === "function"}>
                            <props.ui.Button
                              size="small"
                              variant="contrast"
                              onClick={() => copyCollegiumCommand(pd().command)}
                            >
                              Copy Command
                            </props.ui.Button>
                            <Show when={typeof props.openTerminal === "function"}>
                              <props.ui.Button
                                size="small"
                                variant="neutral"
                                onClick={() => copyAndOpenTerminal(pd().command)}
                              >
                                Copy &amp; Open Terminal
                              </props.ui.Button>
                            </Show>
                          </Show>
                        </div>
                        <div style={{ "font-size": "10px", opacity: 0.75 }}>
                          H1 rule: run in an interactive terminal and type the confirmation phrase to publish.
                        </div>
                      </Show>
                      <Show when={pd().excerpt}>
                        <pre style={{ ...monoPreStyle, "max-height": "160px" }}>{pd().excerpt}</pre>
                      </Show>
                    </div>
                  )}
                </Show>
              </div>

              {/* 3-Tier Memory Browser */}
              <div style={cardStyle}>
                <div style={{ display: "flex", "justify-content": "space-between", "align-items": "center", gap: "6px", "flex-wrap": "wrap" }}>
                  <div style={{ display: "flex", "align-items": "center", gap: "6px" }}>
                    <strong>Notebook</strong>
                    <select
                      aria-label="Notebook scope"
                      value={notebookLane()}
                      onChange={(e: Event) => {
                        const next = (e.target as HTMLSelectElement).value;
                        abortNotebookInFlight();
                        notebookListSeq += 1;
                        notebookReadSeq += 1;
                        setNotebookLane(next);
                        setSelectedNotebookId("");
                        setNotebookDetail(null);
                        setStagingNotice(null);
                        void refreshNotebook({ lane: next, force: true });
                      }}
                      style={{
                        padding: "2px 6px",
                        "font-size": "11px",
                        "border-radius": "4px",
                        border: "1px solid var(--border-weak-base, rgba(128,128,128,0.35))",
                        background: "transparent",
                        color: "inherit",
                      }}
                    >
                      <For each={scopeChoices()}>
                        {(sc) => (
                          <option value={sc} selected={sc === notebookLane()}>
                            {sc}
                          </option>
                        )}
                      </For>
                    </select>
                  </div>
                  <div style={{ display: "flex", gap: "4px", "align-items": "center" }}>
                    <button
                      type="button"
                      style={sizeBtnStyle}
                      title="Decrease notebook list height"
                      disabled={notebookListCollapsed()}
                      onClick={() => setNotebookListHeight((h) => clampPx(h - 60, 72, 520))}
                    >
                      −
                    </button>
                    <button
                      type="button"
                      style={sizeBtnStyle}
                      title="Increase notebook list height"
                      disabled={notebookListCollapsed()}
                      onClick={() => setNotebookListHeight((h) => clampPx(h + 60, 72, 520))}
                    >
                      +
                    </button>
                    <button
                      type="button"
                      style={sizeBtnStyle}
                      onClick={() => setNotebookListCollapsed((c) => !c)}
                    >
                      {notebookListCollapsed() ? "Show" : "Hide"}
                    </button>
                    <RefreshIconButton
                      ui={props.ui}
                      title="Refresh notebook entries"
                      spinning={notebookLoading()}
                      onClick={() => void refreshNotebook({ force: true })}
                    />
                  </div>
                </div>

                {/* Tier selector bar (Project / Staging / Knowledge) */}
                <div style={{ display: "flex", gap: "4px", "flex-wrap": "wrap" }}>
                  <For each={tiers}>
                    {(t) => {
                      const active = () => notebookTier() === t.id;
                      return (
                        <button
                          type="button"
                          onClick={() => {
                            abortNotebookInFlight();
                            notebookListSeq += 1;
                            notebookReadSeq += 1;
                            setNotebookTier(t.id);
                            setNotebookGroupFilter("all");
                            setSelectedNotebookId("");
                            setNotebookDetail(null);
                            setStagingNotice(null);
                            void refreshNotebook({ tier: t.id, force: true });
                          }}
                          style={{
                            padding: "3px 9px",
                            "border-radius": "5px",
                            "font-size": "11px",
                            "font-weight": active() ? 600 : 500,
                            border: active()
                              ? "1px solid var(--border-strong-base, rgba(37,99,235,0.65))"
                              : "1px solid var(--border-weak-base, rgba(128,128,128,0.28))",
                            background: active() ? "rgba(37,99,235,0.14)" : "transparent",
                            color: "inherit",
                            cursor: "pointer",
                          }}
                        >
                          {t.label} ({t.count()})
                          {t.id === "staging" && (notebookList()?.counts.parked ?? 0) > 0
                            ? ` · ${notebookList()!.counts.parked} parked`
                            : ""}
                        </button>
                      );
                    }}
                  </For>
                </div>

                <input
                  type="text"
                  aria-label="Search notebook tier"
                  placeholder={`Search ${tierLabel()} entries (title, tags, tools, text)…`}
                  value={notebookQuery()}
                  onInput={(e: Event) => {
                    setNotebookQuery((e.target as HTMLInputElement).value);
                    clearNotebookSearchTimer();
                    notebookSearchTimer = setTimeout(() => {
                      notebookSearchTimer = null;
                      void refreshNotebook({ force: true });
                    }, 180);
                  }}
                  style={{
                    padding: "4px 7px",
                    "font-size": "11px",
                    "border-radius": "4px",
                    border: "1px solid var(--border-weak-base, rgba(128,128,128,0.35))",
                    background: "transparent",
                    color: "inherit",
                  }}
                />

                <Show when={notebookTier() === "skills"}>
                  <div style={{ display: "flex", gap: "4px", "flex-wrap": "wrap" }}>
                    <For
                      each={[
                        { id: "all", label: "All" },
                        { id: "always-on", label: "Always on" },
                        { id: "on-demand", label: "On demand" },
                        { id: "adopted", label: "Adopted" },
                      ]}
                    >
                      {(g) => {
                        const active = () => notebookGroupFilter() === g.id;
                        return (
                          <button
                            type="button"
                            onClick={() => setNotebookGroupFilter(g.id)}
                            style={{
                              padding: "2px 7px",
                              "border-radius": "9999px",
                              "font-size": "10px",
                              "font-weight": active() ? 600 : 500,
                              border: active()
                                ? "1px solid rgba(37,99,235,0.65)"
                                : "1px solid var(--border-weak-base, rgba(128,128,128,0.28))",
                              background: active() ? "rgba(37,99,235,0.12)" : "transparent",
                              color: "inherit",
                              cursor: "pointer",
                            }}
                          >
                            {g.label}
                          </button>
                        );
                      }}
                    </For>
                  </div>
                </Show>

                <Show when={notebookError()}>
                  <div style={{ "font-size": "11px", color: "#dc2626" }}>{notebookError()}</div>
                </Show>

                <Show when={!notebookListCollapsed()}>
                  <Show
                    when={notebookVisibleEntries().length > 0}
                    fallback={
                      <div style={{ "font-size": "11px", opacity: 0.75 }}>
                        {notebookLoading()
                          ? "Loading notebook…"
                          : notebookTier() === "skills" && notebookGroupFilter() !== "all"
                            ? "No rows in this group."
                            : `No entries in ${tierLabel()}.`}
                      </div>
                    }
                  >
                    <div
                      style={{
                        display: "flex",
                        "flex-direction": "column",
                        gap: "4px",
                        height: `${notebookListHeight()}px`,
                        overflow: "auto",
                      }}
                    >
                      <For each={notebookVisibleEntries()}>
                        {(item, index) => {
                          const isSelected = () => selectedNotebookId() === item.id;
                          // P0: one header per delivery group, only in the Knowledge tier.
                          const showGroup = () => {
                            if (!listIsKnowledge() || !groupLabel(item.group)) return false;
                            if (index() === 0) return true;
                            const list = notebookVisibleEntries();
                            return list[index() - 1]?.group !== item.group;
                          };
                          return (
                            <>
                              <Show when={showGroup()}>
                                <div
                                  style={{
                                    "font-size": "9.5px",
                                    "font-weight": 600,
                                    "text-transform": "uppercase",
                                    "letter-spacing": "0.04em",
                                    opacity: 0.6,
                                    "margin-top": index() === 0 ? 0 : "6px",
                                    "padding-left": "2px",
                                  }}
                                >
                                  {groupLabel(item.group)}
                                </div>
                              </Show>
                              <button
                                type="button"
                                onClick={() => void openNotebookEntry(item)}
                              style={{
                                "text-align": "left",
                                padding: "5px 7px",
                                "border-radius": "4px",
                                border: isSelected()
                                  ? "1px solid rgba(37,99,235,0.65)"
                                  : "1px solid var(--border-weak-base, rgba(128,128,128,0.22))",
                                background: isSelected() ? "rgba(37,99,235,0.12)" : "transparent",
                                color: "inherit",
                                cursor: "pointer",
                                display: "flex",
                                "flex-direction": "column",
                                gap: "2px",
                                opacity: item.parked ? 0.62 : 1,
                              }}
                            >
                              <div style={{ display: "flex", "justify-content": "space-between", "align-items": "center", gap: "6px" }}>
                                <span style={{ "font-size": "11.5px", "font-weight": 600 }}>{item.title}</span>
                                <span style={{ "font-size": "10px", opacity: 0.75, "white-space": "nowrap", "font-family": "monospace" }}>
                                  {item.parked ? "parked · " : ""}
                                  {listIsKnowledge()
                                    ? `read-only · ${item.origin}`
                                    : `${item.entryType} · conf ${item.confidence.toFixed(1)}`}
                                </span>
                              </div>
                              <Show when={item.tags.length > 0}>
                                <div style={{ display: "flex", gap: "4px", "flex-wrap": "wrap" }}>
                                  <For each={item.tags.slice(0, 4)}>
                                    {(tag) => (
                                      <span
                                        style={{
                                          padding: "0 5px",
                                          "border-radius": "9999px",
                                          "font-size": "9.5px",
                                          background: "rgba(128,128,128,0.16)",
                                        }}
                                      >
                                        {tag}
                                      </span>
                                    )}
                                  </For>
                                </div>
                              </Show>
                            </button>
                            </>
                          );
                        }}
                      </For>
                    </div>
                    <div
                      role="separator"
                      aria-label="Resize notebook list"
                      title="Drag to resize notebook list height"
                      style={dragHandleStyle}
                      onMouseDown={(e: MouseEvent) =>
                        startVerticalDrag(e, notebookListHeight(), 72, 520, setNotebookListHeight)
                      }
                    >
                      <span style={{ width: "36px", height: "3px", "border-radius": "9999px", background: "rgba(128,128,128,0.45)" }} />
                    </div>
                  </Show>
                </Show>
              </div>

              <Show when={stagingNotice()}>
                {(sn) => (
                  <div
                    style={{
                      ...cardStyle,
                      border: sn().ok ? "1px solid rgba(22,163,74,0.45)" : "1px solid rgba(217,119,6,0.55)",
                      background: sn().ok ? "rgba(22,163,74,0.08)" : "rgba(217,119,6,0.10)",
                    }}
                  >
                    <strong style={{ "font-size": "11.5px" }}>
                      {sn().status === "conflict_hold" ? "Conflict Hold — Review Before Confirming" : sn().status}
                    </strong>
                    <span style={{ "font-size": "11px", "white-space": "pre-wrap" }}>{sn().message}</span>
                    <Show when={sn().conflictCandidates.length > 0}>
                      <div style={{ display: "flex", "flex-direction": "column", gap: "4px", "font-size": "10.5px", "font-family": "monospace" }}>
                        <For each={sn().conflictCandidates}>
                          {(c) => (
                            <div>
                              <strong>vs {c.bFilename} ({c.bTier}):</strong> {c.diffs.join("; ")}
                            </div>
                          )}
                        </For>
                      </div>
                    </Show>
                    <Show when={sn().status === "conflict_hold"}>
                      <div style={{ display: "flex", gap: "6px" }}>
                        <props.ui.Button
                          size="small"
                          variant="contrast"
                          busy={stagingBusy()}
                          onClick={() => void runStagingAction(sn().entryId, "confirm_acknowledge")}
                        >
                          Confirm Anyway (Acknowledge)
                        </props.ui.Button>
                      </div>
                    </Show>
                  </div>
                )}
              </Show>

              <Show when={curDoc()}>
                {(entry) => (
                  <div style={cardStyle}>
                    <div style={{ display: "flex", "justify-content": "space-between", "align-items": "flex-start", gap: "6px", "flex-wrap": "wrap" }}>
                      <div style={{ display: "flex", "flex-direction": "column", gap: "2px", flex: "1 1 200px" }}>
                        <strong style={{ "font-size": "12.5px" }}>{entry().title}</strong>
                        <span style={{ "font-size": "10px", opacity: 0.72, "font-family": "monospace" }}>
                          {entry().relPath || entry().name}
                        </span>
                      </div>
                      <div style={{ display: "flex", gap: "4px", "align-items": "center" }}>
                        <button
                          type="button"
                          style={sizeBtnStyle}
                          title="Shrink entry view"
                          onClick={() => setNotebookDetailHeight((h) => clampPx(h - 80, 180, 900))}
                        >
                          −
                        </button>
                        <button
                          type="button"
                          style={sizeBtnStyle}
                          title="Expand entry view"
                          onClick={() => setNotebookDetailHeight((h) => clampPx(h + 80, 180, 900))}
                        >
                          +
                        </button>
                        <button
                          type="button"
                          style={sizeBtnStyle}
                          onClick={() => setNotebookRaw((r) => !r)}
                        >
                          {notebookRaw() ? "Rendered" : "Raw"}
                        </button>
                      </div>
                    </div>

                    {/* Staging action controls (Confirm / Park / Reject) */}
                    <Show when={entry().tier === "staging" && entry().ok}>
                      <div style={{ display: "flex", gap: "6px", "flex-wrap": "wrap" }}>
                        <props.ui.Button
                          size="small"
                          variant="contrast"
                          busy={stagingBusy()}
                          onClick={() => void runStagingAction(entry().id, "confirm")}
                        >
                          Confirm -&gt; Project
                        </props.ui.Button>
                        <props.ui.Button
                          size="small"
                          variant="neutral"
                          busy={stagingBusy()}
                          onClick={() => void runStagingAction(entry().id, entry().parked ? "unpark" : "park")}
                        >
                          {entry().parked ? "Unpark" : "Park"}
                        </props.ui.Button>
                        <props.ui.Button
                          size="small"
                          variant="ghost"
                          busy={stagingBusy()}
                          onClick={() => void runStagingAction(entry().id, "reject")}
                        >
                          Reject -&gt; Archive
                        </props.ui.Button>
                      </div>
                    </Show>

                    {/* Provenance grid */}
                    <div
                      style={{
                        display: "grid",
                        "grid-template-columns": "auto 1fr",
                        gap: "2px 10px",
                        "font-size": "10.5px",
                        "padding-top": "4px",
                        "border-top": "1px solid var(--border-weak-base, rgba(128,128,128,0.22))",
                      }}
                    >
                      <span style={{ opacity: 0.65 }}>TYPE</span>
                      <span style={{ "font-family": "monospace" }}>{entry().entryType}</span>
                      <span style={{ opacity: 0.65 }}>CONFIDENCE</span>
                      <span style={{ "font-family": "monospace" }}>
                        {entry().confidence} · obs {entry().observationCount}
                        {entry().parked ? " · PARKED" : ""}
                      </span>
                      <Show when={entry().source}>
                        <span style={{ opacity: 0.65 }}>SOURCE</span>
                        <span style={{ "font-family": "monospace" }}>{entry().source}</span>
                      </Show>
                      <Show when={entry().tools.length > 0}>
                        <span style={{ opacity: 0.65 }}>TOOLS</span>
                        <span style={{ "font-family": "monospace" }}>{entry().tools.join(", ")}</span>
                      </Show>
                      <Show when={entry().tags.length > 0}>
                        <span style={{ opacity: 0.65 }}>TAGS</span>
                        <span style={{ "font-family": "monospace" }}>{entry().tags.join(", ")}</span>
                      </Show>
                      <Show when={entry().created}>
                        <span style={{ opacity: 0.65 }}>CREATED</span>
                        <span style={{ "font-family": "monospace" }}>{entry().created}</span>
                      </Show>
                      <Show when={entry().sessions.length > 0}>
                        <span style={{ opacity: 0.65 }}>SESSIONS</span>
                        <span style={{ "font-family": "monospace" }}>{entry().sessions.join(", ")}</span>
                      </Show>
                    </div>

                    <div style={{ "max-height": `${notebookDetailHeight()}px`, overflow: "auto", "padding-top": "4px" }}>
                      <Show
                        when={!notebookRaw() && props.ui.Markdown}
                        fallback={
                          <pre style={{ ...monoPreStyle, "max-height": `${notebookDetailHeight()}px` }}>
                            {notebookRaw() ? entry().rawMarkdown : entry().bodyMarkdown || entry().rawMarkdown}
                          </pre>
                        }
                      >
                        <props.ui.Markdown text={entry().bodyMarkdown || "_(empty)_"} />
                      </Show>
                    </div>

                    <div
                      role="separator"
                      aria-label="Resize notebook detail"
                      title="Drag to resize entry view height"
                      style={dragHandleStyle}
                      onMouseDown={(e: MouseEvent) =>
                        startVerticalDrag(e, notebookDetailHeight(), 180, 900, setNotebookDetailHeight)
                      }
                    >
                      <span style={{ width: "36px", height: "3px", "border-radius": "9999px", background: "rgba(128,128,128,0.45)" }} />
                    </div>
                  </div>
                )}
              </Show>
            </>
          );
        })()}
      </Show>

      {/* TAB 5: DIAGNOSTICS (D0/D1 preserved) */}
      <Show when={viewTab() === "diagnostics"}>
        <div style={{ "font-size": "11.5px", opacity: 0.85 }}>
          Server: {props.serverName} ({props.serverId}) · Last poll: {snap()?.checkedAt || "—"}
        </div>
        <div style={cardStyle}>
          <div style={{ display: "flex", "justify-content": "space-between", "align-items": "center" }}>
            <strong>Subsystems</strong>
            <RefreshIconButton
              ui={props.ui}
              title="Refresh subsystem health"
              spinning={props.refreshingHealth()}
              onClick={props.onRefreshHealth}
            />
          </div>
          <div style={{ "font-size": "11px" }}>Tools: {h()?.tools.state ?? "..."} — {h()?.tools.detail ?? "probing"}</div>
          <div style={{ "font-size": "11px" }}>Memory: {h()?.memory.state ?? "..."} — {h()?.memory.detail ?? "probing"}</div>
          <div style={{ "font-size": "11px" }}>Perspicacite: {h()?.perspicacite.state ?? "..."} — {h()?.perspicacite.detail ?? "probing"}</div>
          <div style={{ "font-size": "11px" }}>Cluster: {h()?.cluster.state ?? "..."} — {h()?.cluster.detail ?? "probing"}</div>
        </div>
        <div style={{ display: "flex", gap: "8px", "flex-wrap": "wrap" }}>
          <props.ui.Button size="small" variant="neutral" busy={probing()} onClick={runProbe}>
            Probe Bridge
          </props.ui.Button>
          <props.ui.Button size="small" variant="contrast" busy={testing()} onClick={runGate}>
            Test PTY Gate
          </props.ui.Button>
        </div>
        <Show when={probe()}>
          <pre style={monoPreStyle}>{probe()}</pre>
        </Show>
        <Show when={gate()}>
          <pre style={monoPreStyle}>{gate()}</pre>
        </Show>
      </Show>

      {/* TAB 6: SETTINGS (model choices) */}
      <Show when={viewTab() === "settings"}>
        <div style={cardStyle}>
          <div style={{ display: "flex", "justify-content": "space-between", "align-items": "center", gap: "6px" }}>
            <strong>Models</strong>
            <RefreshIconButton
              ui={props.ui}
              title="Refresh model settings"
              spinning={settingsBusy()}
              onClick={() => void refreshModelSettings()}
            />
          </div>
          <div style={{ "font-size": "11px", opacity: 0.8 }}>
            Stored in {modelSettings()?.settings.path || "opencode_cc_mem/.magnolia/llm-setup.json"}.
            A memory-model change applies at the next launch.
          </div>
          <Show when={settingsNotice()}>
            {(n) => (
              <div
                style={{
                  padding: "5px 7px",
                  "border-radius": "4px",
                  "font-size": "11px",
                  border: n().ok ? "1px solid rgba(22,163,74,0.45)" : "1px solid rgba(220,38,38,0.45)",
                  background: n().ok ? "rgba(22,163,74,0.08)" : "rgba(220,38,38,0.08)",
                }}
              >
                {n().text}
              </div>
            )}
          </Show>
          <div style={{ display: "flex", "flex-direction": "column", gap: "4px" }}>
            <div style={{ "font-size": "11px", "font-weight": 600 }}>Main</div>
            <div style={{ display: "flex", gap: "4px", "align-items": "center", "flex-wrap": "wrap" }}>
              <input
                value={settingsMain()}
                aria-label="Main model"
                onInput={(e: Event) => setSettingsMain((e.target as HTMLInputElement).value)}
                style={settingsInputStyle()}
              />
              <props.ui.Button
                size="small"
                variant="neutral"
                busy={settingsBusy()}
                onClick={() => void saveMainModel()}
              >
                Save
              </props.ui.Button>
            </div>
          </div>
          <div style={{ display: "flex", "flex-direction": "column", gap: "4px" }}>
            <div style={{ "font-size": "11px", "font-weight": 600 }}>Memory</div>
            <div style={{ display: "flex", gap: "4px", "align-items": "center", "flex-wrap": "wrap" }}>
              <input
                value={settingsMemory()}
                aria-label="Memory model"
                onInput={(e: Event) => setSettingsMemory((e.target as HTMLInputElement).value)}
                style={settingsInputStyle()}
              />
              <input
                value={settingsProvider()}
                aria-label="Memory provider"
                placeholder="provider (optional)"
                onInput={(e: Event) => setSettingsProvider((e.target as HTMLInputElement).value)}
                style={settingsInputStyle()}
              />
              <props.ui.Button
                size="small"
                variant="ghost"
                busy={settingsBusy()}
                onClick={() => void verifyMemoryModel()}
              >
                Verify
              </props.ui.Button>
              <props.ui.Button
                size="small"
                variant="neutral"
                busy={settingsBusy()}
                onClick={() => void saveMemoryModel()}
              >
                Save + verify
              </props.ui.Button>
              <span style={{ "font-size": "10px", opacity: 0.75 }}>
                {modelSettings()?.settings.memoryEnabled ? "enabled" : "off"}
              </span>
            </div>
          </div>
        </div>
      </Show>
    </div>
  );
}
