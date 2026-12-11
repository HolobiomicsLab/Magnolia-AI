import { createEffect, createSignal, onCleanup, Show, untrack } from "solid-js";
import { Command, Panel, Plugin, Slot, type PanelTab } from "@opencode/plugin/gui";
import bundled3DmolScript from "../assets/3Dmol-min.js?raw";
import {
  attachChatNoteVia,
  insertChatTextVia,
  terminalKeybindText,
  toggleTerminalVia,
  type ArtifactChatNote,
} from "./chat_context.js";
import {
  buildTargetCommand,
  resolveEndpointMode,
  runCommandSpec,
  type BridgeTarget,
  type CommandSpec,
  type ConfiguredMode,
} from "./bridge.js";
import { MagnoliaBridgeIpc } from "./contract.js";
import {
  classifyWorkspace,
  HEALTH_PROBE_PY,
  parseHealthProbeStdout,
  projectFromWorkspaceLabel,
  type HealthProbeResult,
  type HealthState,
  type WorkspaceMode,
} from "./health.js";
import {
  assertInboxAckId,
  buildApproveGoalSpec,
  buildApproveWorkItemSpec,
  buildControlGoalSpec,
  buildControlWorkItemSpec,
  buildRejectGoalSpec,
  buildWatchPollSpec,
  parseFrontInboxAckStdout,
  parseWatchActionResult,
  parseWatchPollStdout,
  type PollWatchResult,
  type WatchActionResult,
} from "./watch.js";
import {
  buildListArtifactsSpec,
  buildReadArtifactSpec,
  parseListArtifactsStdout,
  parseReadArtifactStdout,
  type ListArtifactsResult,
  type ReadArtifactResult,
} from "./artifacts.js";
import {
  buildActStagingEntrySpec,
  buildCollegiumStatusSpec,
  buildListNotebookSpec,
  buildOpenCollegiumObserveSpec,
  buildPreviewCollegiumDraftSpec,
  buildReadNotebookEntrySpec,
  parseLastJsonLine,
  type ActStagingEntryResult,
  type GetCollegiumStatusResult,
  type ListNotebookResult,
  type OpenCollegiumObserveResult,
  type PreviewCollegiumDraftResult,
  type ReadNotebookEntryResult,
} from "./notebook.js";
import {
  buildGetModelSettingsSpec,
  buildSetModelSettingsSpec,
  buildVerifyModelSettingSpec,
  type GetModelSettingsResult,
  type SetModelSettingsResult,
  type VerifyModelSettingResult,
} from "./settings.js";
import { WatchPanel, type WatchViewTab } from "./watch_panel.js";
import {
  buildMolViewTailSpec,
  parseMolViewTailStdout,
  type MolViewerState,
} from "./mol_view.js";

const WATCH_TAB_ID = "watch";
const HEALTH_POLL_MS = 15_000;
const PTY_SELF_TEST_CODE =
  "import sys;raise SystemExit(0 if sys.stdin.isatty() else 3)";
const PROBE_FRONT_CODE =
  "import importlib.util,sys;print(1 if importlib.util.find_spec(sys.argv[1]) else 0)";

type DotVisualState = HealthState | "connecting";

function optionString(options: Record<string, unknown> | undefined, key: string): string {
  if (!options) return "";
  const value = options[key];
  return typeof value === "string" ? value.trim() : "";
}

function configuredMode(options: Record<string, unknown> | undefined): ConfiguredMode {
  const value = options?.["mode"];
  if (value === "local" || value === "wsl" || value === "ssh" || value === "auto") {
    return value;
  }
  return "auto";
}

function combineSignals(
  a?: AbortSignal,
  b?: AbortSignal,
): { readonly signal: AbortSignal; cleanup(): void } {
  const controller = new AbortController();
  const sources = [a, b].filter((s): s is AbortSignal => Boolean(s));
  if (sources.some((s) => s.aborted)) {
    controller.abort();
    return { signal: controller.signal, cleanup: () => {} };
  }
  const onAbort = () => controller.abort();
  for (const s of sources) {
    s.addEventListener("abort", onAbort, { once: true });
  }
  return {
    signal: controller.signal,
    cleanup() {
      for (const s of sources) {
        s.removeEventListener("abort", onAbort);
      }
    },
  };
}

function dotColor(state: DotVisualState): string {
  if (state === "up") return "#16a34a";
  if (state === "down") return "#dc2626";
  if (state === "connecting") return "#d97706";
  return "#9ca3af";
}

function modeBadgeStyle(workspaceMode: WorkspaceMode): Record<string, string | number> {
  const isFront = workspaceMode === "front";
  return {
    display: "inline-flex",
    "align-items": "center",
    gap: "5px",
    padding: "1px 7px",
    "border-radius": "9999px",
    "font-size": "11px",
    "font-weight": 500,
    border: isFront
      ? "1px solid rgba(22, 163, 74, 0.35)"
      : "1px solid rgba(217, 119, 6, 0.45)",
    color: isFront ? "#15803d" : "#b45309",
    background: isFront ? "rgba(22, 163, 74, 0.08)" : "rgba(217, 119, 6, 0.10)",
    "white-space": "nowrap",
  };
}

function HealthDot(props: {
  readonly label: string;
  readonly state: DotVisualState;
  readonly detail: string;
}) {
  return (
    <span
      title={`${props.label}: ${props.detail}`}
      style={{
        display: "inline-flex",
        "align-items": "center",
        gap: "4px",
        "font-size": "11px",
        opacity: props.state === "disabled" || props.state === "na" ? 0.65 : 0.9,
        "white-space": "nowrap",
      }}
    >
      <span
        style={{
          width: "7px",
          height: "7px",
          "border-radius": "9999px",
          background: dotColor(props.state),
          display: "inline-block",
        }}
      />
      <span>{props.label}</span>
    </span>
  );
}

function resolveRepoRootFromCtx(
  options: Record<string, unknown> | undefined,
  envFallback = false,
): string {
  const fromOpts = optionString(options, "repoRoot");
  if (fromOpts) return fromOpts;
  if (envFallback && typeof process !== "undefined" && process.env) {
    return (process.env.MAGNOLIA_REPO_ROOT || "").trim();
  }
  return "";
}

export function resolveTargetForMain(
  ctx: Parameters<Plugin.MainSetup>[0],
  serverId?: string,
): {
  readonly target: BridgeTarget;
  readonly sameMachine: boolean;
  readonly serverUrl: string;
} {
  const requestedId = serverId?.trim();
  const lookupId = requestedId || "sidecar";
  const endpoint = ctx.serverEndpoints.get(lookupId);

  let sameMachine: boolean;
  let serverUrl: string;
  if (endpoint) {
    sameMachine = endpoint.sameMachine;
    serverUrl = endpoint.url;
  } else if (requestedId && /^https?:\/\//i.test(requestedId)) {
    sameMachine = false;
    serverUrl = requestedId;
  } else if (!requestedId || requestedId === "sidecar") {
    sameMachine = process.platform !== "win32";
    serverUrl = "";
  } else {
    throw new Error(`Unknown server endpoint: ${requestedId}`);
  }

  const opts = ctx.options as Record<string, unknown>;
  const repoRoot = resolveRepoRootFromCtx(opts, true);
  if (!repoRoot) {
    throw new Error(
      "Magnolia desktop plugin requires options.repoRoot (or MAGNOLIA_REPO_ROOT) in opencode.json",
    );
  }

  const pythonBin =
    optionString(opts, "pythonBin") ||
    (process.env.MAGNOLIA_PYTHON || "").trim() ||
    `${repoRoot.replace(/\/+$/, "")}/.venv/bin/python3`;

  const mode = resolveEndpointMode(
    process.platform,
    sameMachine,
    configuredMode(opts),
    serverUrl,
  );

  const wslDistro = optionString(opts, "wslDistro") || undefined;
  const sshHost = optionString(opts, "sshHost") || undefined;

  return {
    target: {
      mode,
      repoRoot,
      pythonBin,
      wslDistro,
      sshHost,
    },
    sameMachine,
    serverUrl,
  };
}

function emptyHealthFallback(
  mode: "local" | "wsl" | "ssh",
  repoRoot: string,
  sessionDirectory: string | undefined,
  detail: string,
): HealthProbeResult & { readonly mode: "local" | "wsl" | "ssh" } {
  const ws = classifyWorkspace(repoRoot, sessionDirectory);
  return {
    ok: false,
    checkedAt: new Date().toISOString(),
    mode,
    workspaceMode: ws.workspaceMode,
    workspaceLabel: ws.workspaceLabel,
    tools: { state: "down", label: "Tools", detail },
    memory: { state: "down", label: "Memory", detail },
    perspicacite: { state: "down", label: "Perspicacite", detail },
    cluster: { state: "na", label: "Cluster", detail },
    detail,
  };
}

function emptyWatchFallback(
  mode: "local" | "wsl" | "ssh",
  message: string,
): PollWatchResult {
  return {
    ok: false,
    checkedAt: new Date().toISOString(),
    mode,
    frontAvailable: false,
    message,
    selectedLane: "",
    lanes: [],
    goals: [],
    activeGoal: null,
    goalError: "",
    jobs: [],
    totalJobs: 0,
    pendingCount: 0,
    inboxDigest: "",
    inboxEntries: [],
  };
}

export default Plugin.define({
  i18n: {
    en: {
      "badge.title": "Magnolia Front",
      "tab.title": "Magnolia",
      "command.openWatch": "Open Magnolia Watch Panel",
      "panel.title": "Magnolia Watch",
      "health.refresh": "Refresh subsystem health",
      "terminal.toggle": "Toggle terminal",
    },
  },

  main(ctx) {
    // D6: per-target byte offset into the view-command JSONL written by the
    // server-side magnolia_view_structure tool (see index.ts). A target's
    // first poll uses -1 (EOF sentinel), so prior sessions' commands are
    // never replayed onto a newly opened structure.
    const molViewOffsets = new Map<string, number>();
    const molViewInFlight = new Set<string>();
    const executeWatchAction = async (
      serverId: string | undefined,
      actionLabel: string,
      callerSignal: AbortSignal | undefined,
      buildSpec: (target: BridgeTarget) => CommandSpec,
      timeoutMs = 20_000,
    ): Promise<WatchActionResult> => {
      const combined = combineSignals(callerSignal, ctx.signal);
      try {
        const { target } = resolveTargetForMain(ctx, serverId);
        const spec = buildSpec(target);
        const res = await runCommandSpec(spec, {
          signal: combined.signal,
          timeoutMs,
        });
        return parseWatchActionResult(res, actionLabel);
      } catch (err) {
        return {
          ok: false,
          action: actionLabel,
          exitCode: -1,
          usedPty: false,
          message: err instanceof Error ? err.message : String(err),
          payloadJson: "",
        };
      } finally {
        combined.cleanup();
      }
    };

    ctx.provide(MagnoliaBridgeIpc, {
      async pollMolViewCommands(input, caller) {
        const combined = combineSignals(caller.signal, ctx.signal);
        let key = "";
        try {
          const { target } = resolveTargetForMain(ctx, input.serverId);
          key = `${target.mode}:${target.repoRoot}`;
          // Serialize polls per target: an overlapping poll must not read the
          // same byte offset twice (SSH/WSL can exceed the 1.5 s interval).
          if (molViewInFlight.has(key)) return { commands: [] };
          molViewInFlight.add(key);
          const offset = molViewOffsets.has(key) ? molViewOffsets.get(key)! : -1;
          const res = await runCommandSpec(
            buildMolViewTailSpec(target, offset),
            { signal: combined.signal, timeoutMs: 10_000 },
          );
          if (res.exitCode !== 0) return { commands: [] };
          const parsed = parseMolViewTailStdout(res.stdout);
          molViewOffsets.set(key, parsed.offset);
          return { commands: [...parsed.commands] };
        } catch {
          return { commands: [] };
        } finally {
          if (key) molViewInFlight.delete(key);
          combined.cleanup();
        }
      },
      async probeEnvironment(input, caller) {
        const combined = combineSignals(caller.signal, ctx.signal);
        try {
          const { target, sameMachine, serverUrl } = resolveTargetForMain(
            ctx,
            input.serverId,
          );
          const res = await runCommandSpec(
            buildTargetCommand(target, [
              target.pythonBin,
              "-c",
              PROBE_FRONT_CODE,
              "router_runner.front",
            ]),
            { signal: combined.signal },
          );
          const frontAvailable = res.exitCode === 0 && res.stdout.trim() === "1";
          return {
            ok: res.exitCode === 0,
            os: process.platform,
            mode: target.mode,
            sameMachine,
            serverUrl,
            repoRoot: target.repoRoot,
            pythonBin: target.pythonBin,
            frontAvailable,
            message:
              res.exitCode === 0
                ? frontAvailable
                  ? "router_runner.front reachable"
                  : "python ok, router_runner.front not found in repoRoot"
                : res.stderr.trim() || `probe exited ${res.exitCode}`,
          };
        } catch (err) {
          return {
            ok: false,
            os: process.platform,
            mode: resolveEndpointMode(
              process.platform,
              process.platform !== "win32",
              configuredMode(ctx.options as Record<string, unknown>),
            ),
            sameMachine: false,
            serverUrl: "",
            repoRoot: "",
            pythonBin: "",
            frontAvailable: false,
            message: err instanceof Error ? err.message : String(err),
          };
        } finally {
          combined.cleanup();
        }
      },

      async runPtyGateSelfTest(input, caller) {
        const combined = combineSignals(caller.signal, ctx.signal);
        try {
          const { target } = resolveTargetForMain(ctx, input.serverId);
          const noPty = await runCommandSpec(
            buildTargetCommand(target, [target.pythonBin, "-c", PTY_SELF_TEST_CODE], {
              requirePty: false,
            }),
            { signal: combined.signal },
          );
          const withPty = await runCommandSpec(
            buildTargetCommand(target, [target.pythonBin, "-c", PTY_SELF_TEST_CODE], {
              requirePty: true,
            }),
            { signal: combined.signal },
          );
          const nonTtyBlocked = noPty.exitCode === 3;
          const ptyAllowed = withPty.exitCode === 0;
          return {
            ok: nonTtyBlocked && ptyAllowed,
            nonTtyBlocked,
            ptyAllowed,
            nonTtyExitCode: noPty.exitCode,
            ptyExitCode: withPty.exitCode,
            detail: `mode=${target.mode} nonTTY=${noPty.exitCode} pty=${withPty.exitCode}`,
          };
        } catch (err) {
          return {
            ok: false,
            nonTtyBlocked: false,
            ptyAllowed: false,
            nonTtyExitCode: -1,
            ptyExitCode: -1,
            detail: err instanceof Error ? err.message : String(err),
          };
        } finally {
          combined.cleanup();
        }
      },

      async probeHealth(input, caller) {
        const combined = combineSignals(caller.signal, ctx.signal);
        const opts = ctx.options as Record<string, unknown>;
        const fallbackMode = resolveEndpointMode(
          process.platform,
          process.platform !== "win32",
          configuredMode(opts),
        );
        try {
          const { target } = resolveTargetForMain(ctx, input.serverId);
          const sessionDirectory = input.sessionDirectory?.trim() || "";
          const serveConfigPath = optionString(opts, "serveConfigPath");
          const res = await runCommandSpec(
            buildTargetCommand(
              target,
              [
                target.pythonBin,
                "-",
                "stdin",
                sessionDirectory,
                serveConfigPath,
              ],
              { requirePty: false, stdinText: HEALTH_PROBE_PY },
            ),
            { signal: combined.signal, timeoutMs: 8000 },
          );
          if (res.exitCode !== 0) {
            const msg = res.stderr.trim() || `health probe exited ${res.exitCode}`;
            return emptyHealthFallback(
              target.mode,
              target.repoRoot,
              sessionDirectory || undefined,
              msg,
            );
          }
          const parsed = parseHealthProbeStdout(
            res.stdout,
            target.repoRoot,
            sessionDirectory || undefined,
          );
          return {
            ...parsed,
            mode: target.mode,
          };
        } catch (err) {
          const msg = err instanceof Error ? err.message : String(err);
          const repoRoot = resolveRepoRootFromCtx(opts, true);
          return emptyHealthFallback(
            fallbackMode,
            repoRoot,
            input.sessionDirectory,
            msg,
          );
        } finally {
          combined.cleanup();
        }
      },

      async pollWatch(input, caller) {
        const combined = combineSignals(caller.signal, ctx.signal);
        const opts = ctx.options as Record<string, unknown>;
        const fallbackMode = resolveEndpointMode(
          process.platform,
          process.platform !== "win32",
          configuredMode(opts),
        );
        try {
          const { target } = resolveTargetForMain(ctx, input.serverId);
          const spec = buildWatchPollSpec(target, input);
          const res = await runCommandSpec(spec, {
            signal: combined.signal,
            timeoutMs: 12_000,
          });
          if (res.exitCode !== 0) {
            return emptyWatchFallback(
              target.mode,
              res.stderr.trim() || `watch poll exited ${res.exitCode}`,
            );
          }
          return parseWatchPollStdout(res.stdout, target.mode);
        } catch (err) {
          return emptyWatchFallback(
            fallbackMode,
            err instanceof Error ? err.message : String(err),
          );
        } finally {
          combined.cleanup();
        }
      },

      async ackFrontInbox(input, caller) {
        const combined = combineSignals(caller.signal, ctx.signal);
        try {
          const ids = (input.ids ?? [])
            .filter(
              (id): id is string => typeof id === "string" && id.trim().length > 0,
            )
            .slice(0, 100)
            .map((id) => assertInboxAckId(id));
          if (ids.length === 0) {
            return { ok: false, unread: 0, message: "no inbox ids to ack" };
          }
          const { target } = resolveTargetForMain(ctx, input.serverId);
          const argv = [target.pythonBin, "-m", "router_runner.front", "inbox"];
          for (const id of ids) argv.push("--ack", id);
          const res = await runCommandSpec(buildTargetCommand(target, argv), {
            signal: combined.signal,
            timeoutMs: 20_000,
          });
          if (res.exitCode !== 0) {
            return {
              ok: false,
              unread: 0,
              message: res.stderr.trim() || `front inbox exited ${res.exitCode}`,
            };
          }
          // front inbox prints pretty-printed multi-line JSON.
          const parsed = parseFrontInboxAckStdout(res.stdout);
          return {
            ok: parsed.ok,
            unread: parsed.unread,
            message: `acked ${ids.length} item(s)${
              parsed.message ? `: ${parsed.message}` : ""
            }`,
          };
        } catch (err) {
          return {
            ok: false,
            unread: 0,
            message: err instanceof Error ? err.message : String(err),
          };
        } finally {
          combined.cleanup();
        }
      },

      async approveGoalStep(input, caller) {
        return await executeWatchAction(
          input.serverId,
          "goal.approve",
          caller.signal,
          (target) => buildApproveGoalSpec(target, input),
        );
      },

      async rejectGoalStep(input, caller) {
        return await executeWatchAction(
          input.serverId,
          "goal.reject",
          caller.signal,
          (target) => buildRejectGoalSpec(target, input),
        );
      },

      async controlGoal(input, caller) {
        return await executeWatchAction(
          input.serverId,
          `goal.${input.action}`,
          caller.signal,
          (target) => buildControlGoalSpec(target, input),
          25_000,
        );
      },

      async approveWorkItem(input, caller) {
        return await executeWatchAction(
          input.serverId,
          `${input.kind}.approve`,
          caller.signal,
          (target) => buildApproveWorkItemSpec(target, input),
        );
      },

      async controlWorkItem(input, caller) {
        return await executeWatchAction(
          input.serverId,
          `change.${input.action}`,
          caller.signal,
          (target) => buildControlWorkItemSpec(target, input),
          25_000,
        );
      },

      async listArtifacts(input, caller): Promise<ListArtifactsResult> {
        const combined = combineSignals(caller.signal, ctx.signal);
        try {
          const { target } = resolveTargetForMain(ctx, input.serverId);
          const spec = buildListArtifactsSpec(target, {
            lane: input.lane,
            goalId: input.goalId,
            workItemId: input.workItemId,
          });
          const res = await runCommandSpec(spec, {
            signal: combined.signal,
            timeoutMs: 12_000,
          });
          if (res.exitCode !== 0) {
            return {
              ok: false,
              checkedAt: new Date().toISOString(),
              lane: input.lane,
              laneRoot: "",
              message: res.stderr.trim() || `artifact list exited ${res.exitCode}`,
              artifacts: [],
            };
          }
          return parseListArtifactsStdout(res.stdout);
        } catch (err) {
          return {
            ok: false,
            checkedAt: new Date().toISOString(),
            lane: input.lane,
            laneRoot: "",
            message: err instanceof Error ? err.message : String(err),
            artifacts: [],
          };
        } finally {
          combined.cleanup();
        }
      },

      async readArtifact(input, caller): Promise<ReadArtifactResult> {
        const combined = combineSignals(caller.signal, ctx.signal);
        try {
          const { target } = resolveTargetForMain(ctx, input.serverId);
          const spec = buildReadArtifactSpec(target, {
            lane: input.lane,
            relPath: input.relPath,
            maxBytes: input.maxBytes,
          });
          const res = await runCommandSpec(spec, {
            signal: combined.signal,
            timeoutMs: 15_000,
          });
          if (res.exitCode !== 0) {
            return {
              ok: false,
              lane: input.lane,
              relPath: input.relPath,
              name: input.relPath.split("/").pop() || input.relPath,
              ext: "",
              category: "data",
              mime: "text/plain",
              encoding: "utf8",
              content: "",
              sizeBytes: 0,
              truncated: false,
              message: res.stderr.trim() || `artifact read exited ${res.exitCode}`,
            };
          }
          return parseReadArtifactStdout(res.stdout);
        } catch (err) {
          return {
            ok: false,
            lane: input.lane,
            relPath: input.relPath,
            name: input.relPath.split("/").pop() || input.relPath,
            ext: "",
            category: "data",
            mime: "text/plain",
            encoding: "utf8",
            content: "",
            sizeBytes: 0,
            truncated: false,
            message: err instanceof Error ? err.message : String(err),
          };
        } finally {
          combined.cleanup();
        }
      },

      async loadViewerAsset(input) {
        if (input.asset !== "3dmol") {
          return {
            ok: false,
            asset: input.asset,
            script: "",
            message: `Unknown viewer asset: ${input.asset}`,
          };
        }
        try {
          if (typeof bundled3DmolScript === "string" && bundled3DmolScript.length > 0) {
            return {
              ok: true,
              asset: "3dmol",
              script: bundled3DmolScript,
              message: `loaded inlined 3Dmol-min.js (${bundled3DmolScript.length} bytes)`,
            };
          }
          const fs = await import("node:fs/promises");
          const path = await import("node:path");
          const candidates = [
            typeof __dirname === "string" ? path.resolve(__dirname, "../assets/3Dmol-min.js") : "",
            typeof __dirname === "string" ? path.resolve(__dirname, "assets/3Dmol-min.js") : "",
            path.resolve(process.cwd(), "assets/3Dmol-min.js"),
          ].filter(Boolean);
          for (const cand of candidates) {
            try {
              const script = await fs.readFile(cand, "utf8");
              if (script.length > 0) {
                return {
                  ok: true,
                  asset: "3dmol",
                  script,
                  message: `loaded ${cand} (${script.length} bytes)`,
                };
              }
            } catch {
              // try next candidate
            }
          }
          return {
            ok: false,
            asset: "3dmol",
            script: "",
            message: `Bundled 3Dmol-min.js not found in: ${candidates.join(", ")}`,
          };
        } catch (err) {
          return {
            ok: false,
            asset: "3dmol",
            script: "",
            message: err instanceof Error ? err.message : String(err),
          };
        }
      },

      async listNotebook(input, caller): Promise<ListNotebookResult> {
        const combined = combineSignals(caller.signal, ctx.signal);
        const tier = input.tier || "entries";
        const lane = (input.lane || "").trim();
        try {
          const { target } = resolveTargetForMain(ctx, input.serverId);
          const spec = buildListNotebookSpec(target, {
            lane,
            tier,
            query: input.query,
          });
          const res = await runCommandSpec(spec, {
            signal: combined.signal,
            timeoutMs: 12_000,
          });
          if (res.exitCode !== 0) {
            throw new Error(res.stderr.trim() || `notebook list exited ${res.exitCode}`);
          }
          const parsed = parseLastJsonLine(res.stdout, "notebook list");
          const counts = (parsed.counts || {}) as Record<string, unknown>;
          return {
            ok: Boolean(parsed.ok),
            checkedAt:
              typeof parsed.checkedAt === "string"
                ? parsed.checkedAt
                : new Date().toISOString(),
            lane: typeof parsed.lane === "string" ? parsed.lane : lane,
            projectDir: typeof parsed.projectDir === "string" ? parsed.projectDir : "",
            magnoliaDir: typeof parsed.magnoliaDir === "string" ? parsed.magnoliaDir : "",
            tier,
            counts: {
              entries: typeof counts.entries === "number" ? counts.entries : 0,
              staging: typeof counts.staging === "number" ? counts.staging : 0,
              parked: typeof counts.parked === "number" ? counts.parked : 0,
              skills: typeof counts.skills === "number" ? counts.skills : 0,
            },
            entries: Array.isArray(parsed.entries)
              ? (parsed.entries as ListNotebookResult["entries"])
              : [],
            message: typeof parsed.message === "string" ? parsed.message : "",
          };
        } catch (err) {
          return {
            ok: false,
            checkedAt: new Date().toISOString(),
            lane,
            projectDir: "",
            magnoliaDir: "",
            tier,
            counts: { entries: 0, staging: 0, parked: 0, skills: 0 },
            entries: [],
            message: err instanceof Error ? err.message : String(err),
          };
        } finally {
          combined.cleanup();
        }
      },

      async readNotebookEntry(input, caller): Promise<ReadNotebookEntryResult> {
        const combined = combineSignals(caller.signal, ctx.signal);
        const lane = (input.lane || "").trim();
        try {
          const { target } = resolveTargetForMain(ctx, input.serverId);
          const spec = buildReadNotebookEntrySpec(target, {
            lane,
            tier: input.tier,
            entryId: input.entryId,
          });
          const res = await runCommandSpec(spec, {
            signal: combined.signal,
            timeoutMs: 12_000,
          });
          if (res.exitCode !== 0) {
            throw new Error(res.stderr.trim() || `notebook read exited ${res.exitCode}`);
          }
          const p = parseLastJsonLine(res.stdout, "notebook read");
          return {
            ok: Boolean(p.ok),
            lane: typeof p.lane === "string" ? p.lane : lane,
            tier: input.tier,
            id: typeof p.id === "string" ? p.id : input.entryId,
            name: typeof p.name === "string" ? p.name : input.entryId,
            title: typeof p.title === "string" ? p.title : input.entryId,
            entryType: typeof p.entryType === "string" ? p.entryType : "note",
            description: typeof p.description === "string" ? p.description : "",
            confidence: typeof p.confidence === "number" ? p.confidence : 0,
            observationCount: typeof p.observationCount === "number" ? p.observationCount : 0,
            source: typeof p.source === "string" ? p.source : "",
            created: typeof p.created === "string" ? p.created : "",
            updated: typeof p.updated === "string" ? p.updated : "",
            lastVerified: typeof p.lastVerified === "string" ? p.lastVerified : "",
            parked: Boolean(p.parked),
            tags: Array.isArray(p.tags) ? (p.tags as string[]) : [],
            tools: Array.isArray(p.tools) ? (p.tools as string[]) : [],
            sessions: Array.isArray(p.sessions) ? (p.sessions as string[]) : [],
            frontmatterJson: typeof p.frontmatterJson === "string" ? p.frontmatterJson : "{}",
            bodyMarkdown: typeof p.bodyMarkdown === "string" ? p.bodyMarkdown : "",
            rawMarkdown: typeof p.rawMarkdown === "string" ? p.rawMarkdown : "",
            relPath: typeof p.relPath === "string" ? p.relPath : "",
            message: typeof p.message === "string" ? p.message : "",
          };
        } catch (err) {
          return {
            ok: false,
            lane,
            tier: input.tier,
            id: input.entryId,
            name: input.entryId,
            title: input.entryId,
            entryType: "note",
            description: "",
            confidence: 0,
            observationCount: 0,
            source: "",
            created: "",
            updated: "",
            lastVerified: "",
            parked: false,
            tags: [],
            tools: [],
            sessions: [],
            frontmatterJson: "{}",
            bodyMarkdown: "",
            rawMarkdown: "",
            relPath: "",
            message: err instanceof Error ? err.message : String(err),
          };
        } finally {
          combined.cleanup();
        }
      },

      async actStagingEntry(input, caller): Promise<ActStagingEntryResult> {
        const combined = combineSignals(caller.signal, ctx.signal);
        const lane = (input.lane || "").trim();
        try {
          const { target } = resolveTargetForMain(ctx, input.serverId);
          const spec = buildActStagingEntrySpec(target, {
            lane,
            entryId: input.entryId,
            action: input.action,
          });
          const res = await runCommandSpec(spec, {
            signal: combined.signal,
            timeoutMs: 20_000,
          });
          if (res.exitCode !== 0) {
            throw new Error(res.stderr.trim() || `staging action exited ${res.exitCode}`);
          }
          const p = parseLastJsonLine(res.stdout, "staging action");
          return {
            ok: Boolean(p.ok),
            status: typeof p.status === "string" ? p.status : "error",
            action: input.action,
            entryId: input.entryId,
            destPath: typeof p.destPath === "string" ? p.destPath : "",
            message: typeof p.message === "string" ? p.message : "",
            conflictCandidates: Array.isArray(p.conflictCandidates)
              ? (p.conflictCandidates as ActStagingEntryResult["conflictCandidates"])
              : [],
          };
        } catch (err) {
          return {
            ok: false,
            status: "error",
            action: input.action,
            entryId: input.entryId,
            destPath: "",
            message: err instanceof Error ? err.message : String(err),
            conflictCandidates: [],
          };
        } finally {
          combined.cleanup();
        }
      },

      async getCollegiumStatus(input, caller): Promise<GetCollegiumStatusResult> {
        const combined = combineSignals(caller.signal, ctx.signal);
        try {
          const { target } = resolveTargetForMain(ctx, input.serverId);
          const spec = buildCollegiumStatusSpec(target, { profile: input.profile });
          const res = await runCommandSpec(spec, {
            signal: combined.signal,
            timeoutMs: 10_000,
          });
          if (res.exitCode !== 0) {
            throw new Error(res.stderr.trim() || `collegium status exited ${res.exitCode}`);
          }
          const p = parseLastJsonLine(res.stdout, "collegium status");
          return {
            ok: Boolean(p.ok),
            available: Boolean(p.available),
            configured: Boolean(p.configured),
            profile: typeof p.profile === "string" ? p.profile : "default",
            profiles: Array.isArray(p.profiles) ? (p.profiles as string[]) : [],
            memberId: typeof p.memberId === "string" ? p.memberId : "",
            serverUrl: typeof p.serverUrl === "string" ? p.serverUrl : "",
            message: typeof p.message === "string" ? p.message : "",
            drafts: Array.isArray(p.drafts)
              ? (p.drafts as GetCollegiumStatusResult["drafts"])
              : [],
          };
        } catch (err) {
          return {
            ok: false,
            available: false,
            configured: false,
            profile: input.profile || "default",
            profiles: [],
            memberId: "",
            serverUrl: "",
            message: err instanceof Error ? err.message : String(err),
            drafts: [],
          };
        } finally {
          combined.cleanup();
        }
      },

      async openCollegiumObserve(input, caller): Promise<OpenCollegiumObserveResult> {
        const combined = combineSignals(caller.signal, ctx.signal);
        try {
          const { target } = resolveTargetForMain(ctx, input.serverId);
          const spec = buildOpenCollegiumObserveSpec(target, {
            profile: input.profile,
            page: input.page,
          });
          const res = await runCommandSpec(spec, {
            signal: combined.signal,
            timeoutMs: 12_000,
          });
          if (res.exitCode !== 0) {
            throw new Error(res.stderr.trim() || `collegium observe exited ${res.exitCode}`);
          }
          const p = parseLastJsonLine(res.stdout, "collegium observe");
          const rawUrl = typeof p.url === "string" ? p.url.trim() : "";
          const safeHttpUrl = /^https?:\/\/\S+$/i.test(rawUrl) ? rawUrl : "";
          return {
            ok: Boolean(p.ok) && Boolean(safeHttpUrl),
            url: safeHttpUrl,
            page: input.page,
            memberId: typeof p.memberId === "string" ? p.memberId : "",
            message:
              Boolean(p.ok) && !safeHttpUrl
                ? "Refused non-http(s) Observatory URL"
                : typeof p.message === "string"
                  ? p.message
                  : "",
          };
        } catch (err) {
          return {
            ok: false,
            url: "",
            page: input.page,
            memberId: "",
            message: err instanceof Error ? err.message : String(err),
          };
        } finally {
          combined.cleanup();
        }
      },

      async previewCollegiumDraft(input, caller): Promise<PreviewCollegiumDraftResult> {
        const combined = combineSignals(caller.signal, ctx.signal);
        try {
          const { target } = resolveTargetForMain(ctx, input.serverId);
          const spec = buildPreviewCollegiumDraftSpec(target, {
            profile: input.profile,
            draftId: input.draftId,
          });
          const res = await runCommandSpec(spec, {
            signal: combined.signal,
            timeoutMs: 12_000,
          });
          if (res.exitCode !== 0) {
            throw new Error(res.stderr.trim() || `draft preview exited ${res.exitCode}`);
          }
          const p = parseLastJsonLine(res.stdout, "collegium draft preview");
          return {
            ok: Boolean(p.ok),
            draftId: typeof p.draftId === "string" ? p.draftId : input.draftId,
            project: typeof p.project === "string" ? p.project : "",
            lesson: typeof p.lesson === "string" ? p.lesson : "",
            excerpt: typeof p.excerpt === "string" ? p.excerpt : "",
            command: typeof p.command === "string" ? p.command : `collegium share --draft ${input.draftId}`,
            message: typeof p.message === "string" ? p.message : "",
          };
        } catch (err) {
          return {
            ok: false,
            draftId: input.draftId,
            project: "",
            lesson: "",
            excerpt: "",
            command: `collegium share --draft ${input.draftId}`,
            message: err instanceof Error ? err.message : String(err),
          };
        } finally {
          combined.cleanup();
        }
      },

      async getModelSettings(input, caller): Promise<GetModelSettingsResult> {
        const combined = combineSignals(caller.signal, ctx.signal);
        try {
          const { target } = resolveTargetForMain(ctx, input.serverId);
          const spec = buildGetModelSettingsSpec(target);
          const res = await runCommandSpec(spec, {
            signal: combined.signal,
            timeoutMs: 15_000,
          });
          if (res.exitCode !== 0) {
            throw new Error(res.stderr.trim() || `model settings exited ${res.exitCode}`);
          }
          const p = parseLastJsonLine(res.stdout, "model settings");
          const raw = (p.settings || {}) as Record<string, unknown>;
          return {
            ok: Boolean(p.ok),
            settings: {
              mainModel: typeof raw.mainModel === "string" ? raw.mainModel : "",
              memoryModel: typeof raw.memoryModel === "string" ? raw.memoryModel : "",
              memoryProvider: typeof raw.memoryProvider === "string" ? raw.memoryProvider : "",
              memoryEnabled: raw.memoryEnabled === true,
              path: typeof raw.path === "string" ? raw.path : "",
            },
            message: typeof p.message === "string" ? p.message : "",
          };
        } catch (err) {
          return {
            ok: false,
            settings: { mainModel: "", memoryModel: "", memoryProvider: "", memoryEnabled: false, path: "" },
            message: err instanceof Error ? err.message : String(err),
          };
        } finally {
          combined.cleanup();
        }
      },

      async setModelSettings(input, caller): Promise<SetModelSettingsResult> {
        const combined = combineSignals(caller.signal, ctx.signal);
        try {
          const { target } = resolveTargetForMain(ctx, input.serverId);
          const spec = buildSetModelSettingsSpec(target, {
            mainModel: input.mainModel,
            memoryModel: input.memoryModel,
            memoryProvider: input.memoryProvider,
            verify: input.verify,
          });
          // verify makes one real memory call; allow for a slow provider.
          const res = await runCommandSpec(spec, {
            signal: combined.signal,
            timeoutMs: 180_000,
          });
          if (res.exitCode !== 0) {
            throw new Error(res.stderr.trim() || `model settings exited ${res.exitCode}`);
          }
          const p = parseLastJsonLine(res.stdout, "model settings save");
          const raw = (p.settings || {}) as Record<string, unknown>;
          return {
            ok: Boolean(p.ok),
            verified: p.verified === true,
            settings: {
              mainModel: typeof raw.mainModel === "string" ? raw.mainModel : "",
              memoryModel: typeof raw.memoryModel === "string" ? raw.memoryModel : "",
              memoryProvider: typeof raw.memoryProvider === "string" ? raw.memoryProvider : "",
              memoryEnabled: raw.memoryEnabled === true,
              path: typeof raw.path === "string" ? raw.path : "",
            },
            message: typeof p.message === "string" ? p.message : "",
          };
        } catch (err) {
          return {
            ok: false,
            verified: false,
            settings: { mainModel: "", memoryModel: "", memoryProvider: "", memoryEnabled: false, path: "" },
            message: err instanceof Error ? err.message : String(err),
          };
        } finally {
          combined.cleanup();
        }
      },

      async verifyModelSetting(input, caller): Promise<VerifyModelSettingResult> {
        const combined = combineSignals(caller.signal, ctx.signal);
        try {
          const { target } = resolveTargetForMain(ctx, input.serverId);
          const spec = buildVerifyModelSettingSpec(target, {
            model: input.model,
            provider: input.provider,
          });
          const res = await runCommandSpec(spec, {
            signal: combined.signal,
            timeoutMs: 180_000,
          });
          if (res.exitCode !== 0) {
            throw new Error(res.stderr.trim() || `model verify exited ${res.exitCode}`);
          }
          const p = parseLastJsonLine(res.stdout, "model verify");
          return {
            ok: p.ok === true,
            message: typeof p.message === "string" ? p.message : "",
          };
        } catch (err) {
          return { ok: false, message: err instanceof Error ? err.message : String(err) };
        } finally {
          combined.cleanup();
        }
      },
    });

  },

  setup(ctx) {
    const bridge = ctx.main(MagnoliaBridgeIpc);
    const repoRoot = resolveRepoRootFromCtx(
      ctx.options as Record<string, unknown> | undefined,
      false,
    );

    // D6 follow-up: window-lifetime viewer state. WatchPanel can unmount when
    // the Terminal pane or a side panel opens; these maps outlive it. Keyed by
    // session, so a tab switch cannot restore another project's artifact.
    const molViewerStates = new Map<string, MolViewerState>();
    const molViewerActive = new Map<
      string,
      { viewTab: WatchViewTab; artifactLane: string; selectedArtifactPath: string }
    >();

    const [health, setHealth] = createSignal<
      (HealthProbeResult & { readonly directory?: string }) | null
    >(null);
    const [healthError, setHealthError] = createSignal<string>("");
    const [refreshingHealth, setRefreshingHealth] = createSignal(false);
    const healthInFlight = new Set<AbortController>();
    let healthSeq = 0;

    const abortAllHealth = () => {
      for (const controller of healthInFlight) {
        controller.abort();
      }
      healthInFlight.clear();
    };

    const workspaceFor = (sessionDirectory?: string) => {
      const lexical = classifyWorkspace(repoRoot, sessionDirectory);
      const probed = health();
      if (
        lexical.workspaceMode === "outside" &&
        sessionDirectory &&
        probed &&
        probed.directory === sessionDirectory &&
        sessionDirectory === ctx.sessions.current()?.directory
      ) {
        return {
          workspaceMode: probed.workspaceMode,
          workspaceLabel: probed.workspaceLabel,
          project: projectFromWorkspaceLabel(probed.workspaceMode, probed.workspaceLabel),
        };
      }
      return lexical;
    };

    const currentWorkspace = () => {
      const session = ctx.sessions.current();
      return workspaceFor(session?.directory);
    };

    const v2ServerDot = (): { readonly state: DotVisualState; readonly detail: string } => {
      const session = ctx.sessions.current();
      if (session) {
        const s = session.server;
        if (!s.compatible) {
          return { state: "down", detail: `${s.name} (${s.id}): incompatible version` };
        }
        if (s.connected) {
          return { state: "up", detail: `${s.name} (${s.id}): connected` };
        }
        return { state: "connecting", detail: `${s.name} (${s.id}): connecting` };
      }
      const ids = ctx.servers?.list() ?? [];
      const refs = ids
        .map((id) => ctx.servers.get(id))
        .filter((ref): ref is NonNullable<typeof ref> => Boolean(ref));
      const external = refs.filter((ref) => !ref.builtin);
      const candidates = external.length > 0 ? external : refs;
      const incompatible = candidates.find((ref) => !ref.compatible);
      if (incompatible) {
        return {
          state: "down",
          detail: `${incompatible.name} (${incompatible.id}): incompatible version`,
        };
      }
      const connected = candidates.find((ref) => ref.connected && ref.compatible);
      if (connected) {
        return { state: "up", detail: `${connected.name} (${connected.id}): connected` };
      }
      return { state: "connecting", detail: "Open a session to connect to Magnolia v2 server" };
    };

    const refreshHealth = async (opts: { readonly force?: boolean } = {}) => {
      const session = ctx.sessions.current();
      if (!session && !opts.force) {
        return;
      }
      if (!opts.force && healthInFlight.size > 0) {
        return;
      }
      if (opts.force) {
        abortAllHealth();
      }
      const mySeq = ++healthSeq;
      const serverId = session?.server.id;
      const sessionDirectory = session?.directory;
      const controller = new AbortController();
      healthInFlight.add(controller);
      const combined = combineSignals(controller.signal, ctx.signal);
      setRefreshingHealth(true);
      try {
        const res = await bridge.probeHealth(
          { serverId, sessionDirectory },
          { signal: combined.signal },
        );
        if (ctx.signal.aborted || controller.signal.aborted || mySeq !== healthSeq) {
          return;
        }
        const nowSession = ctx.sessions.current();
        if (
          (nowSession?.server.id ?? undefined) !== serverId ||
          (nowSession?.directory ?? undefined) !== sessionDirectory
        ) {
          return;
        }
        setHealth({ ...res, directory: sessionDirectory });
        setHealthError("");
      } catch (err) {
        if (!ctx.signal.aborted && !controller.signal.aborted && mySeq === healthSeq) {
          setHealthError(err instanceof Error ? err.message : String(err));
        }
      } finally {
        combined.cleanup();
        healthInFlight.delete(controller);
        if (!ctx.signal.aborted) {
          setRefreshingHealth(healthInFlight.size > 0);
        }
      }
    };

    createEffect(() => {
      const session = ctx.sessions.current();
      void session?.server.id;
      void session?.directory;
      untrack(() => {
        healthSeq += 1;
        abortAllHealth();
        setHealth(null);
        setHealthError("");
        setRefreshingHealth(false);
        if (session) {
          void refreshHealth({ force: true });
        }
      });
    });

    const pollTimer = setInterval(() => {
      if (ctx.signal.aborted) return;
      if (typeof document !== "undefined" && document.hidden) return;
      if (!ctx.sessions.current()) return;
      void refreshHealth();
    }, HEALTH_POLL_MS);
    if (typeof pollTimer === "object" && "unref" in pollTimer) {
      pollTimer.unref();
    }

    onCleanup(() => {
      healthSeq += 1;
      clearInterval(pollTimer);
      abortAllHealth();
    });

    const watchTab: PanelTab = {
      id: WATCH_TAB_ID,
      get title() {
        return ctx.t("tab.title");
      },
      closable: "hover",
      fallback: true,
    };

    const openWatch = () => {
      const session = ctx.sessions.current();
      if (!session) return;
      ctx.layout.open(`${ctx.id}:${WATCH_TAB_ID}`, session);
    };

    // D7: chat context + OpenCode Desktop's own terminal pane. No shell access
    // is added to this plugin: the user types into the host's terminal.
    const toggleTerminal = () => void toggleTerminalVia(ctx);
    const terminalKeybind = () => terminalKeybindText(ctx);
    const attachChatNote = (note: ArtifactChatNote) => void attachChatNoteVia(ctx, note);

    ctx.add(Command, () => ({
      id: "open-watch",
      title: ctx.t("command.openWatch"),
      slash: { name: "magnolia-watch" },
      enabled: Boolean(ctx.sessions.current()),
      run: () => openWatch(),
    }));

    ctx.add(Slot, {
      at: "session.header",
      order: 10,
      render: (input) => {
        const toggle = () =>
          ctx.layout.toggle(`${ctx.id}:${WATCH_TAB_ID}`, input.session);
        const ws = () => workspaceFor(input.session.directory);
        const terminalTip = () => {
          const key = terminalKeybind();
          return key ? `${ctx.t("terminal.toggle")} (${key})` : ctx.t("terminal.toggle");
        };
        return (
          <div style={{ display: "inline-flex", "align-items": "center", gap: "6px" }}>
            <Show
              when={!input.compact}
              fallback={
                <span
                  style={modeBadgeStyle(ws().workspaceMode)}
                  title={
                    ws().project
                      ? `Magnolia project: ${ws().project}`
                      : `Not a Magnolia project: ${input.session.directory}`
                  }
                >
                  <span
                    style={{
                      width: "6px",
                      height: "6px",
                      "border-radius": "9999px",
                      background:
                        ws().workspaceMode === "front" ? "#16a34a" : "#d97706",
                    }}
                  />
                  {ws().project || "No project"}
                </span>
              }
            >
              <span
                style={modeBadgeStyle(ws().workspaceMode)}
                title={
                  ws().project
                    ? `Magnolia project: ${ws().project}`
                    : `Not a Magnolia project: ${input.session.directory}`
                }
              >
                <span
                  style={{
                    width: "6px",
                    height: "6px",
                    "border-radius": "9999px",
                    background:
                      ws().workspaceMode === "front" ? "#16a34a" : "#d97706",
                  }}
                />
                {ws().project || "No project"}
              </span>
            </Show>
            <Show
              when={!input.compact}
              fallback={
                <ctx.ui.Tooltip value={ctx.t("badge.title")}>
                  <ctx.ui.IconButton
                    icon="sliders"
                    label={ctx.t("badge.title")}
                    size="small"
                    variant="ghost"
                    onClick={toggle}
                  />
                </ctx.ui.Tooltip>
              }
            >
              <ctx.ui.Button
                size="small"
                variant="ghost"
                icon="sliders"
                onClick={toggle}
              >
                {ctx.t("badge.title")}
              </ctx.ui.Button>
            </Show>
            <ctx.ui.Tooltip value={terminalTip()}>
              <ctx.ui.IconButton
                icon="terminal"
                label={ctx.t("terminal.toggle")}
                size="small"
                variant="ghost"
                onClick={toggleTerminal}
              />
            </ctx.ui.Tooltip>
          </div>
        );
      },
    });

    ctx.add(Slot, {
      at: "window.bottom",
      order: 10,
      render: () => {
        const ws = () => currentWorkspace();
        const h = () => health();
        const v2 = () => v2ServerDot();
        return (
          <div
            style={{
              display: "flex",
              "align-items": "center",
              "justify-content": "space-between",
              gap: "12px",
              padding: "4px 12px",
              "font-size": "11px",
              "border-top": "1px solid var(--border-weak-base, rgba(128,128,128,0.2))",
            }}
          >
            <div style={{ display: "flex", "align-items": "center", gap: "10px", "flex-wrap": "wrap" }}>
              <span
                style={modeBadgeStyle(ws().workspaceMode)}
                title={
                  ws().project
                    ? `Magnolia project: ${ws().project}`
                    : "This session is not inside a Magnolia project"
                }
              >
                {ws().project || "No project"}
              </span>
              <HealthDot label="v2" state={v2().state} detail={v2().detail} />
              <HealthDot
                label="Tools"
                state={h()?.tools.state ?? (ctx.sessions.current() ? "connecting" : "na")}
                detail={h()?.tools.detail ?? "Open a session or click refresh to probe"}
              />
              <HealthDot
                label="Memory"
                state={h()?.memory.state ?? (ctx.sessions.current() ? "connecting" : "na")}
                detail={h()?.memory.detail ?? "Open a session or click refresh to probe"}
              />
              <HealthDot
                label="Perspicacite"
                state={h()?.perspicacite.state ?? (ctx.sessions.current() ? "connecting" : "na")}
                detail={h()?.perspicacite.detail ?? "Open a session or click refresh to probe"}
              />
              <HealthDot
                label="Cluster"
                state={h()?.cluster.state ?? (ctx.sessions.current() ? "connecting" : "na")}
                detail={h()?.cluster.detail ?? "Open a session or click refresh to probe"}
              />
            </div>
            <div style={{ display: "flex", "align-items": "center", gap: "6px" }}>
              <Show when={healthError()}>
                <span style={{ color: "#dc2626" }} title={healthError()}>
                  probe error
                </span>
              </Show>
              <ctx.ui.Tooltip value={ctx.t("health.refresh")}>
                <ctx.ui.IconButton
                  icon="refresh"
                  label={ctx.t("health.refresh")}
                  size="small"
                  variant="ghost"
                  busy={refreshingHealth()}
                  onClick={() => void refreshHealth({ force: true })}
                />
              </ctx.ui.Tooltip>
            </div>
          </div>
        );
      },
    });

    ctx.add(Panel, {
      id: WATCH_TAB_ID,
      region: "side",
      width: 520,
      list: (input) => (input.open.includes(WATCH_TAB_ID) ? [watchTab] : []),
      render: (props) => (
        <WatchPanel
          ui={{ Button: ctx.ui.Button, Markdown: ctx.ui.Markdown }}
          t={(key) => ctx.t(key)}
          rootSignal={ctx.signal}
          bridge={bridge}
          serverId={props.session.server.id}
          serverName={props.session.server.name}
          sessionKey={props.session.key}
          sessionDirectory={props.session.directory}
          project={() => classifyWorkspace(repoRoot, props.session.directory).project}
          workspace={() => workspaceFor(props.session.directory)}
          modeBadgeStyle={modeBadgeStyle}
          health={health}
          refreshingHealth={refreshingHealth}
          onRefreshHealth={() => void refreshHealth({ force: true })}
          openExternalUrl={(url) => {
            if (/^https?:\/\/\S+$/i.test(url.trim())) {
              ctx.system?.openExternal(url.trim());
            }
          }}
          copyText={(text) => ctx.system?.copy(text)}
          insertChatText={(text) => void insertChatTextVia(ctx, text)}
          attachChatNote={attachChatNote}
          chatOrigin={ctx.id}
          openTerminal={toggleTerminal}
          terminalKeybind={terminalKeybind}
          combineSignals={combineSignals}
          molViewerStates={molViewerStates}
          molViewerActive={molViewerActive}
        />
      ),
    });
  },
});
