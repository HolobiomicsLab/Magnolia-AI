// Pure helpers that turn a selected Artifacts-tab file into chat context:
//  - a composer "note" chip (screen.composer.attach) the model reads as
//    "The user referenced <subject>.", and
//  - a plain path string for screen.composer.insert.
// No host/IPC access here; the Desktop host calls are made in gui.tsx.

export type ArtifactChatIcon =
  | "cube"
  | "photo"
  | "bullet-list"
  | "file-document"
  | "code-lines"
  | "console"
  | "code";

export interface ArtifactChatInfo {
  readonly lane: string;
  /** Absolute lane directory on the server host ("" when unknown). */
  readonly laneRoot: string;
  /** Lane-relative POSIX path, e.g. runs/2026-12-07_dock/docked.pdb. */
  readonly relPath: string;
  readonly name: string;
  readonly category: string;
  readonly sizeBytes: number;
}

/** Structurally compatible with @opencode/plugin/gui ComposerNote. */
export interface ArtifactChatNote {
  readonly type: "note";
  readonly origin: string;
  readonly commentID: string;
  readonly label: string;
  readonly title: string;
  readonly subtitle: string;
  readonly icon: ArtifactChatIcon;
  readonly subject: string;
  readonly comment: string;
}

const ICONS: Readonly<Record<string, ArtifactChatIcon>> = {
  structure: "cube",
  image: "photo",
  table: "bullet-list",
  report: "file-document",
  patch: "code-lines",
  log: "console",
  data: "code",
};

/**
 * File names and paths come from the lane directory, so treat them as
 * untrusted text: drop control characters, neutralize backticks and
 * quotes that could break out of the sentence the model reads, collapse
 * whitespace, and cap the length.
 */
export function sanitizeInline(text: string, max = 300): string {
  const cleaned = String(text)
    // eslint-disable-next-line no-control-regex
    .replace(/[\u0000-\u001f\u007f]+/g, " ")
    .replace(/[`"]/g, "'")
    .replace(/\s+/g, " ")
    .trim();
  return cleaned.length > max ? `${cleaned.slice(0, max - 3)}...` : cleaned;
}

export function formatArtifactBytes(n: number): string {
  if (!Number.isFinite(n) || n < 0) return "0 B";
  if (n < 1024) return `${Math.round(n)} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(2)} MB`;
}

/** Lane-relative path as accepted by magnolia_view_structure. */
export function artifactToolPath(lane: string, relPath: string): string {
  return `opencode_cc_mem/projects/${lane}/${relPath}`;
}

/** Absolute path on the server host, or the repo-relative tool path. */
export function artifactBestPath(info: ArtifactChatInfo): string {
  const root = info.laneRoot.replace(/\/+$/, "");
  if (root.startsWith("/")) return `${root}/${info.relPath}`;
  return artifactToolPath(info.lane, info.relPath);
}

/** Text for composer.insert: the path, quoted only when it has spaces. */
export function artifactInsertText(info: ArtifactChatInfo): string {
  const path = sanitizeInline(artifactBestPath(info), 1024).replace(/'/g, "");
  return /\s/.test(path) ? `"${path}" ` : `${path} `;
}

/** Deterministic id so re-adding the same file replaces its chip. */
export function artifactChipId(lane: string, relPath: string): string {
  const text = `${lane}\n${relPath}`;
  let h = 5381;
  for (let i = 0; i < text.length; i += 1) {
    h = ((h << 5) + h + text.charCodeAt(i)) >>> 0;
  }
  return `magnolia-artifact-${h.toString(16).padStart(8, "0")}`;
}

export function buildArtifactChatNote(
  info: ArtifactChatInfo,
  origin: string,
): ArtifactChatNote {
  const lane = sanitizeInline(info.lane, 80);
  const rel = sanitizeInline(info.relPath, 400);
  const abs = sanitizeInline(artifactBestPath(info), 600);
  const name = sanitizeInline(info.name || rel.split("/").pop() || rel, 120);
  const category = sanitizeInline(info.category || "data", 24);
  const size = formatArtifactBytes(info.sizeBytes);
  let subject =
    `the Magnolia artifact file '${abs}' ` +
    `(project '${lane}', path '${rel}' inside the project, ${category}, ${size})`;
  if (category === "structure") {
    subject +=
      `; to inspect or measure it with the magnolia_view_structure tool use ` +
      `the path '${artifactToolPath(lane, rel)}'`;
  }
  return {
    type: "note",
    origin,
    commentID: artifactChipId(info.lane, info.relPath),
    label: name,
    title: rel,
    subtitle: `project ${lane} | ${category} | ${size}`,
    icon: ICONS[category] ?? "code",
    subject,
    comment: "",
  };
}

// ---------------------------------------------------------------------------
// Host actions. Structural slices of the OpenCode Desktop context so the
// failure paths (no composer, no terminal) are testable without the host.
// ---------------------------------------------------------------------------

export interface ChatHost {
  readonly screen: {
    current(): {
      readonly composer: {
        insert(text: string): void;
        attach(part: ArtifactChatNote): void;
        detach(id: string): void;
      };
    } | undefined;
  };
  readonly toast: {
    show(options: {
      readonly title: string;
      readonly description?: string;
      readonly variant?: "default" | "success" | "error" | "loading";
    }): unknown;
  };
}

export interface TerminalHost {
  readonly commands: { run(id: string): boolean };
  readonly toast: ChatHost["toast"];
  readonly keybinds: { keybind(command: string): readonly string[] };
}

/** OpenCode Desktop's own terminal-pane command (registered only while the host has a terminal). */
export const TERMINAL_TOGGLE_COMMAND = "terminal.toggle";

export function attachChatNoteVia(host: ChatHost, note: ArtifactChatNote): boolean {
  const screen = host.screen.current();
  if (!screen) {
    host.toast.show({
      title: "Open a chat session first",
      description: "There is no chat composer to attach this file to.",
      variant: "error",
    });
    return false;
  }
  try {
    screen.composer.detach(note.commentID);
  } catch {
    // not attached yet
  }
  screen.composer.attach(note);
  host.toast.show({
    title: "Added to chat context",
    description: note.label,
    variant: "success",
  });
  return true;
}

export function insertChatTextVia(host: ChatHost, text: string): boolean {
  const screen = host.screen.current();
  if (!screen) {
    host.toast.show({
      title: "Open a chat session first",
      description: "There is no chat composer to insert into.",
      variant: "error",
    });
    return false;
  }
  screen.composer.insert(text);
  return true;
}

export function toggleTerminalVia(host: TerminalHost): boolean {
  let ok = false;
  try {
    ok = host.commands.run(TERMINAL_TOGGLE_COMMAND);
  } catch {
    ok = false;
  }
  if (!ok) {
    host.toast.show({
      title: "Terminal unavailable",
      description:
        "OpenCode could not open its terminal pane for this session. Open a session on a server that supports terminals, or use the app's terminal shortcut.",
      variant: "error",
    });
  }
  return ok;
}

export function terminalKeybindText(host: Pick<TerminalHost, "keybinds">): string {
  try {
    return host.keybinds.keybind(TERMINAL_TOGGLE_COMMAND).join("+");
  } catch {
    return "";
  }
}
