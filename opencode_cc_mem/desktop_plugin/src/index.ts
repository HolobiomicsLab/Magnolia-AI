import { spawn } from "node:child_process";
import {
  appendFileSync,
  existsSync,
  mkdirSync,
  readFileSync,
  statSync,
  writeFileSync,
} from "node:fs";
import { dirname, join } from "node:path";
import type { Plugin } from "@opencode/plugin";
import {
  MOL_COLOR_SCHEMES,
  MOL_GEOMETRY_PY,
  MOL_PICK_MODES,
  MOL_STYLE_MODES,
  MOL_VIEW_COMMANDS_RELPATH,
  measurementLabel,
  parseMolGeometryStdout,
  validateMolViewCommand,
  vicinityLabel,
  type MolGeometryOp,
  type MolPickMode,
  type MolViewCommand,
} from "./mol_view.js";
import { assertSafeRelPath } from "./artifacts.js";
import { classifyWorkspace } from "./health.js";

// D1 server plugin anchor: type-only @opencode/plugin import keeps dist/index.js
// zero-dependency at runtime so local/Windows registration needs no node_modules.
// D6 adds the magnolia_view_structure tool: exact geometry through a Python
// probe plus declarative view commands appended to a JSONL file that the
// Desktop main process tail-reads (no eval, whitelist only).

function optionString(
  options: Record<string, unknown> | undefined,
  key: string,
): string {
  const v = options?.[key];
  return typeof v === "string" ? v.trim() : "";
}

function resolveRepoRoot(options: Record<string, unknown> | undefined): string {
  return (
    optionString(options, "repoRoot") ||
    (process.env.MAGNOLIA_REPO_ROOT || "").trim() ||
    process.cwd()
  );
}

function resolvePythonBin(
  options: Record<string, unknown> | undefined,
  repoRoot: string,
): string {
  const explicit =
    optionString(options, "pythonBin") ||
    (process.env.MAGNOLIA_PYTHON || "").trim();
  if (explicit) return explicit;
  const venv = join(repoRoot, ".venv", "bin", "python3");
  return existsSync(venv) ? venv : "python3";
}

function runGeometryProbe(params: {
  readonly pythonBin: string;
  readonly repoRoot: string;
  readonly relPath: string;
  readonly op: MolGeometryOp;
  readonly selectors: unknown;
  readonly signal?: AbortSignal;
}): Promise<string> {
  return new Promise((resolvePromise, rejectPromise) => {
    const child = spawn(
      params.pythonBin,
      [
        "-",
        "stdin",
        params.repoRoot,
        params.relPath,
        params.op,
        JSON.stringify(params.selectors),
      ],
      { stdio: ["pipe", "pipe", "pipe"] },
    );
    let stdout = "";
    let stderr = "";
    const timer = setTimeout(() => {
      child.kill("SIGKILL");
      rejectPromise(new Error("geometry probe timed out after 20 s"));
    }, 20_000);
    const onAbort = () => {
      child.kill("SIGKILL");
    };
    params.signal?.addEventListener("abort", onAbort, { once: true });
    child.stdout.on("data", (chunk) => {
      stdout += String(chunk);
    });
    child.stderr.on("data", (chunk) => {
      stderr += String(chunk);
    });
    child.on("error", (err) => {
      clearTimeout(timer);
      params.signal?.removeEventListener("abort", onAbort);
      rejectPromise(err);
    });
    child.on("close", (code) => {
      clearTimeout(timer);
      params.signal?.removeEventListener("abort", onAbort);
      if (code !== 0) {
        rejectPromise(
          new Error(stderr.trim() || `geometry probe exited ${code}`),
        );
        return;
      }
      resolvePromise(stdout);
    });
    child.stdin.on("error", () => {
      // EPIPE when the probe exits early; the close handler reports it.
    });
    child.stdin.write(MOL_GEOMETRY_PY);
    child.stdin.end();
  });
}

const plugin: Plugin.Plugin = {
  id: "magnolia.desktop",
  setup(ctx) {
    const options = ctx.options as Record<string, unknown> | undefined;
    const repoRoot = resolveRepoRoot(options);
    const pythonBin = resolvePythonBin(options, repoRoot);
    const commandsPath = join(repoRoot, MOL_VIEW_COMMANDS_RELPATH);
    // In one-server-many-projects mode the tool must bind to the session
    // project. Single-project servers keep the old behavior.
    const perProjectMode =
      options?.perProjectConfig === true ||
      process.env.MAGNOLIA_PER_PROJECT_CONFIG === "1" ||
      process.env.OPENCODE_DISABLE_PROJECT_CONFIG === "0";

    // The structure tool is server-wide, but a session belongs to one project.
    // Confine every path to the session's project. If the session project
    // cannot be resolved, the tool is off; the 3D viewer itself still works
    // from the Artifacts panel.
    const pathProject = (relPath: string): string => {
      const parts = relPath.split("/");
      const base = parts[0] === "opencode_cc_mem" ? 2 : 0;
      return parts[base] === "projects" && parts[base + 1]
        ? parts[base + 1]
        : "";
    };

    const resolveSessionProject = async (sessionID: string): Promise<string> => {
      if (!sessionID) return "";
      try {
        const session = await ctx.session.get({ sessionID });
        const directory = session?.location?.directory ?? "";
        return classifyWorkspace(repoRoot, directory).project;
      } catch {
        return "";
      }
    };

    const pushViewCommand = (cmd: MolViewCommand): string => {
      // Validate every command at the boundary: `measure` carries atoms parsed
      // from Python stdout, which must not reach the iframe unchecked.
      const valid = validateMolViewCommand(cmd);
      if (!valid) throw new Error("invalid view command");
      mkdirSync(dirname(commandsPath), { recursive: true });
      appendFileSync(commandsPath, JSON.stringify(valid) + "\n", {
        encoding: "utf8",
      });
      // Rotation: keep the last 64 commands once the channel exceeds 64 KB.
      // The GUI tail reader resets its offset when the file shrinks.
      try {
        if (statSync(commandsPath).size > 64 * 1024) {
          const lines = readFileSync(commandsPath, "utf8")
            .split("\n")
            .filter((line) => line.trim());
          writeFileSync(
            commandsPath,
            lines.slice(-64).join("\n") + "\n",
            "utf8",
          );
        }
      } catch {
        // Rotation is best-effort; a failed trim never blocks the command.
      }
      return "View command recorded; the open structure preview applies it within ~2 s.";
    };

    ctx.tool
      .transform((editor) => {
        editor.add({
          name: "magnolia_view_structure",
          description:
            "Control the OpenCode Desktop 3Dmol structure preview and compute exact molecular geometry. " +
            "Actions: measure_distance / measure_angle / measure_dihedral (needs atoms: 2/3/4 selectors, each " +
            "{chain,resi,atom} for PDB or {index} 0-based / {serial}), show_vicinity (resi, optional chain; " +
            "blank or omitted chain = any chain, radius<=50), clear_vicinity, focus_residue (resi, optional " +
            "chain), set_style (styleMode, colorScheme), set_pick_mode (mode). path is the structure file " +
            "relative to the repository root as projects/<lane>/<file> or " +
            "opencode_cc_mem/projects/<lane>/<file> (lane directories may be symlinks; e.g. " +
            "projects/xiulian/runs/2026-12-07_x/pose.pdb). Measurements return exact values in " +
            "Angstrom/degrees and are drawn in the preview; view actions update the preview without " +
            "reloading the structure.",
          input: {
            type: "object",
            additionalProperties: false,
            properties: {
              path: { type: "string" },
              action: {
                type: "string",
                enum: [
                  "measure_distance",
                  "measure_angle",
                  "measure_dihedral",
                  "show_vicinity",
                  "clear_vicinity",
                  "focus_residue",
                  "set_style",
                  "set_pick_mode",
                ],
              },
              atoms: {
                type: "array",
                items: {
                  type: "object",
                  additionalProperties: false,
                  properties: {
                    index: { type: "integer" },
                    serial: { type: "integer" },
                    chain: { type: "string" },
                    resi: { type: "integer" },
                    atom: { type: "string" },
                  },
                },
              },
              styleMode: { type: "string", enum: [...MOL_STYLE_MODES] },
              colorScheme: { type: "string", enum: [...MOL_COLOR_SCHEMES] },
              resi: { type: "integer" },
              chain: { type: "string" },
              radius: { type: "number" },
              mode: { type: "string", enum: [...MOL_PICK_MODES] },
            },
            required: ["path", "action"],
          },
          execute: async (rawInput, context) => {
            const args = (rawInput ?? {}) as Record<string, unknown>;
            const action = typeof args.action === "string" ? args.action : "";
            try {
              const relPath = assertSafeRelPath(
                typeof args.path === "string" ? args.path : "",
              );
              if (perProjectMode) {
                const targetProject = pathProject(relPath);
                const sessionProject = await resolveSessionProject(context.sessionID);
                if (!sessionProject) {
                  return {
                    content:
                      "ERROR: structure tool unavailable in multi-project mode; " +
                      "the session project is unknown. The 3D viewer still works from Artifacts.",
                  };
                }
                if (!targetProject || targetProject !== sessionProject) {
                  return {
                    content:
                      "ERROR: structure tool unavailable in multi-project mode; " +
                      `'${relPath}' is outside the session project '${sessionProject}'. ` +
                      "The 3D viewer still works from Artifacts.",
                  };
                }
              }
              const chain =
                typeof args.chain === "string" ? args.chain.slice(0, 4) : "";
              const resi =
                typeof args.resi === "number" && Number.isSafeInteger(args.resi)
                  ? args.resi
                  : null;
              if (action === "set_style") {
                if (
                  !MOL_STYLE_MODES.includes(
                    args.styleMode as (typeof MOL_STYLE_MODES)[number],
                  )
                ) {
                  return { content: "ERROR: invalid styleMode" };
                }
                if (
                  !MOL_COLOR_SCHEMES.includes(
                    args.colorScheme as (typeof MOL_COLOR_SCHEMES)[number],
                  )
                ) {
                  return { content: "ERROR: invalid colorScheme" };
                }
                return {
                  content: pushViewCommand({
                    kind: "style",
                    styleMode: args.styleMode as (typeof MOL_STYLE_MODES)[number],
                    colorScheme: args.colorScheme as (typeof MOL_COLOR_SCHEMES)[number],
                  }),
                };
              }
              if (action === "set_pick_mode") {
                if (!MOL_PICK_MODES.includes(args.mode as MolPickMode)) {
                  return { content: "ERROR: invalid mode" };
                }
                return {
                  content: pushViewCommand({
                    kind: "pick_mode",
                    mode: args.mode as MolPickMode,
                  }),
                };
              }
              if (action === "clear_vicinity") {
                return { content: pushViewCommand({ kind: "clear_vicinity" }) };
              }
              if (action === "focus_residue") {
                if (resi === null) {
                  return { content: "ERROR: resi (integer) is required" };
                }
                return {
                  content: pushViewCommand({ kind: "focus", resi, chain }),
                };
              }
              if (action === "show_vicinity") {
                if (resi === null) {
                  return { content: "ERROR: resi (integer) is required" };
                }
                const radius =
                  typeof args.radius === "number" && Number.isFinite(args.radius)
                    ? args.radius
                    : 5;
                if (radius <= 0 || radius > 50) {
                  return { content: "ERROR: radius must be in (0, 50]" };
                }
                const stdout = await runGeometryProbe({
                  pythonBin,
                  repoRoot,
                  relPath,
                  op: "vicinity",
                  selectors: { chain, resi, radius },
                  signal: context.signal,
                });
                const parsed = parseMolGeometryStdout(stdout);
                if (!parsed.ok) return { content: `ERROR: ${parsed.message}` };
                const vicinity = { resi, chain, radius };
                pushViewCommand({ kind: "vicinity", vicinity });
                return {
                  content:
                    `${vicinityLabel({ vicinity, atomCount: parsed.atomCount })} in ${relPath}. ` +
                    `Residues: ${parsed.residues.join(", ") || "none"}${parsed.truncated ? " (truncated)" : ""}. ` +
                    "The preview highlights these atoms as sticks.",
                };
              }
              const mode =
                action === "measure_distance"
                  ? "distance"
                  : action === "measure_angle"
                    ? "angle"
                    : action === "measure_dihedral"
                      ? "dihedral"
                      : null;
              if (!mode) return { content: `ERROR: unknown action ${action}` };
              const selectors = Array.isArray(args.atoms) ? args.atoms : [];
              const needed = mode === "distance" ? 2 : mode === "angle" ? 3 : 4;
              if (selectors.length !== needed) {
                return {
                  content: `ERROR: ${action} needs exactly ${needed} atom selectors`,
                };
              }
              if (
                !selectors.every(
                  (s) => typeof s === "object" && s !== null && !Array.isArray(s),
                )
              ) {
                return {
                  content: "ERROR: atoms must be an array of selector objects",
                };
              }
              const stdout = await runGeometryProbe({
                pythonBin,
                repoRoot,
                relPath,
                op: mode,
                selectors,
                signal: context.signal,
              });
              const parsed = parseMolGeometryStdout(stdout);
              if (!parsed.ok) return { content: `ERROR: ${parsed.message}` };
              const unit =
                mode === "distance" ? ("angstrom" as const) : ("degree" as const);
              pushViewCommand({
                kind: "measure",
                mode,
                atoms: parsed.atoms,
                value: parsed.value,
                unit,
              });
              return {
                content:
                  `${measurementLabel({ mode, atoms: parsed.atoms, value: parsed.value })} ` +
                  `(${unit === "angstrom" ? "Angstrom" : "degrees"}, ${relPath}). ` +
                  "The preview draws this measurement.",
              };
            } catch (err) {
              return {
                content: `ERROR: magnolia_view_structure failed: ${err instanceof Error ? err.message : String(err)}`,
              };
            }
          },
        });
      })
      .catch((err) => {
        console.error("magnolia_view_structure registration failed", err);
      });
  },
};

export default plugin;
