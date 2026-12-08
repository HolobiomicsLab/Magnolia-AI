import assert from "node:assert/strict";
import test from "node:test";
import { dirname, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const PLUGIN_ROOT = resolve(__dirname, "..");

const chatCtx = await import(
  pathToFileURL(resolve(PLUGIN_ROOT, "dist", "chat_context.js")).href
);

test("D7 artifact chat context helpers sanitize paths, build ComposerNote, and format insert text", () => {
  assert.equal(chatCtx.sanitizeInline("  hi\n`world` \"x\"\t "), "hi 'world' 'x'");
  assert.equal(chatCtx.sanitizeInline("a".repeat(20), 10), "aaaaaaa...");

  assert.equal(chatCtx.formatArtifactBytes(-1), "0 B");
  assert.equal(chatCtx.formatArtifactBytes(512), "512 B");
  assert.equal(chatCtx.formatArtifactBytes(1536), "1.5 KB");
  assert.equal(chatCtx.formatArtifactBytes(2 * 1024 * 1024), "2.00 MB");

  const structInfo = {
    lane: "front",
    laneRoot: "/tmp/repo/opencode_cc_mem/projects/front/",
    relPath: "runs/2026-12-07_demo/docked.pdb",
    name: "docked.pdb",
    category: "structure",
    sizeBytes: 384_000,
  };
  assert.equal(
    chatCtx.artifactBestPath(structInfo),
    "/tmp/repo/opencode_cc_mem/projects/front/runs/2026-12-07_demo/docked.pdb",
  );
  assert.equal(
    chatCtx.artifactInsertText(structInfo),
    "/tmp/repo/opencode_cc_mem/projects/front/runs/2026-12-07_demo/docked.pdb ",
  );

  const spacedInfo = {
    lane: "front",
    laneRoot: "/tmp/my repo/projects/front",
    relPath: "runs/pose 1.sdf",
    name: "pose 1.sdf",
    category: "structure",
    sizeBytes: 100,
  };
  assert.equal(
    chatCtx.artifactInsertText(spacedInfo),
    '"/tmp/my repo/projects/front/runs/pose 1.sdf" ',
  );

  // Fallback when laneRoot is empty
  assert.equal(
    chatCtx.artifactBestPath({ ...structInfo, laneRoot: "" }),
    "opencode_cc_mem/projects/front/runs/2026-12-07_demo/docked.pdb",
  );

  const id1 = chatCtx.artifactChipId("front", "runs/a.pdb");
  const id2 = chatCtx.artifactChipId("front", "runs/a.pdb");
  const id3 = chatCtx.artifactChipId("goal-pilot", "runs/a.pdb");
  assert.equal(id1, id2);
  assert.notEqual(id1, id3);

  const pdbNote = chatCtx.buildArtifactChatNote(structInfo, "magnolia.desktop");
  assert.equal(pdbNote.type, "note");
  assert.equal(pdbNote.origin, "magnolia.desktop");
  assert.equal(pdbNote.icon, "cube");
  assert.equal(pdbNote.label, "docked.pdb");
  assert.match(pdbNote.subject, /magnolia_view_structure/);
  assert.match(pdbNote.subject, /opencode_cc_mem\/projects\/front\/runs\/2026-12-07_demo\/docked\.pdb/);

  const tblNote = chatCtx.buildArtifactChatNote(
    {
      lane: "goal-pilot",
      laneRoot: "",
      relPath: "runs/metrics.csv",
      name: 'evil`"\n.csv',
      category: "table",
      sizeBytes: 2048,
    },
    "magnolia.desktop",
  );
  assert.equal(tblNote.icon, "bullet-list");
  assert.equal(tblNote.label, "evil'' .csv");
  assert.equal(tblNote.subject.includes("magnolia_view_structure"), false);
});

test("D7 host actions (attach, insert, terminal toggle) handle present and missing host capabilities", () => {
  const toasts = [];
  const detached = [];
  const attached = [];
  const inserted = [];
  const note = chatCtx.buildArtifactChatNote(
    {
      lane: "front",
      laneRoot: "",
      relPath: "runs/dock.pdb",
      name: "dock.pdb",
      category: "structure",
      sizeBytes: 1024,
    },
    "magnolia.desktop",
  );

  // Missing screen -> error toast, returns false
  const noScreenHost = {
    screen: { current: () => undefined },
    toast: { show: (t) => toasts.push(t) },
  };
  assert.equal(chatCtx.attachChatNoteVia(noScreenHost, note), false);
  assert.equal(chatCtx.insertChatTextVia(noScreenHost, "x "), false);
  assert.equal(toasts.length, 2);
  assert.equal(toasts[0].variant, "error");
  assert.equal(toasts[1].variant, "error");

  // Present screen (even if detach throws) -> attaches and shows success toast
  toasts.length = 0;
  const okHost = {
    screen: {
      current: () => ({
        composer: {
          detach(id) {
            detached.push(id);
            throw new Error("not present");
          },
          attach(part) {
            attached.push(part);
          },
          insert(txt) {
            inserted.push(txt);
          },
        },
      }),
    },
    toast: { show: (t) => toasts.push(t) },
  };
  assert.equal(chatCtx.attachChatNoteVia(okHost, note), true);
  assert.deepEqual(detached, [note.commentID]);
  assert.deepEqual(attached, [note]);
  assert.equal(toasts[0].variant, "success");
  assert.equal(chatCtx.insertChatTextVia(okHost, "abc "), true);
  assert.deepEqual(inserted, ["abc "]);

  // Terminal toggle & keybind helper
  const termCalls = [];
  const termToasts = [];
  const termHostOk = {
    commands: { run: (id) => { termCalls.push(id); return true; } },
    toast: { show: (t) => termToasts.push(t) },
    keybinds: { keybind: () => ["Ctrl", "`"] },
  };
  assert.equal(chatCtx.toggleTerminalVia(termHostOk), true);
  assert.deepEqual(termCalls, [chatCtx.TERMINAL_TOGGLE_COMMAND]);
  assert.equal(termToasts.length, 0);
  assert.equal(chatCtx.terminalKeybindText(termHostOk), "Ctrl+`");

  const termHostFail = {
    commands: { run: () => false },
    toast: { show: (t) => termToasts.push(t) },
    keybinds: {
      keybind: () => {
        throw new Error("unbound");
      },
    },
  };
  assert.equal(chatCtx.toggleTerminalVia(termHostFail), false);
  assert.equal(termToasts.length, 1);
  assert.equal(termToasts[0].variant, "error");
  assert.equal(chatCtx.terminalKeybindText(termHostFail), "");
});
