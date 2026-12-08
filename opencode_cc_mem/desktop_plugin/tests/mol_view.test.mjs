import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { homedir, tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import test from "node:test";
import { pathToFileURL, fileURLToPath } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const PLUGIN_ROOT = resolve(__dirname, "..");
const PYTHON_BIN = process.env.MAGNOLIA_PYTHON || "python3";

const mv = await import(
  pathToFileURL(resolve(PLUGIN_ROOT, "dist", "mol_view.js")).href
);
const artifacts = await import(
  pathToFileURL(resolve(PLUGIN_ROOT, "dist", "artifacts.js")).href
);
const serverPlugin = (
  await import(pathToFileURL(resolve(PLUGIN_ROOT, "dist", "index.js")).href)
).default;

const ATOM_A = { index: 0, serial: 1, chain: "A", resi: 1, resn: "ALA", atom: "CA" };
const ATOM_B = { index: 1, serial: 2, chain: "A", resi: 2, resn: "ALA", atom: "CA" };
const ATOM_C = { index: 2, serial: 3, chain: "A", resi: 3, resn: "GLY", atom: "N" };
const ATOM_D = { index: 3, serial: 4, chain: "A", resi: 3, resn: "GLY", atom: "C" };

function pdbAtom(serial, name, resn, chain, resi, x, y, z) {
  const s = String(serial).padStart(5);
  const n = name.padEnd(4);
  const r = String(resi).padStart(4);
  const f = (v) => v.toFixed(3).padStart(8);
  return `ATOM  ${s} ${n} ${resn.padStart(3)} ${chain}${r}    ${f(x)}${f(y)}${f(z)}`;
}

// Geometry fixture with analytically known values:
// A:1 CA - A:2 CA distance = 5.0; atoms 3,4,5 form a 90 deg angle;
// atoms 6,7,8,9 form a +90 deg dihedral; atoms 6,7,8,10 form 180 deg.
const PDB_LINES = [
  pdbAtom(1, "CA", "ALA", "A", 1, 0.0, 0.0, 0.0),
  pdbAtom(2, "CA", "ALA", "A", 2, 3.0, 4.0, 0.0),
  pdbAtom(3, "CA", "ALA", "A", 3, 1.0, 0.0, 0.0),
  pdbAtom(4, "CB", "ALA", "A", 3, 0.0, 0.0, 0.0),
  pdbAtom(5, "CG", "ALA", "A", 3, 0.0, 1.0, 0.0),
  pdbAtom(6, "N", "GLY", "A", 4, 0.0, 1.0, 0.0),
  pdbAtom(7, "CA", "GLY", "A", 4, 0.0, 0.0, 0.0),
  pdbAtom(8, "C", "GLY", "A", 4, 1.0, 0.0, 0.0),
  pdbAtom(9, "O", "GLY", "A", 4, 1.0, 0.0, 1.0),
  pdbAtom(10, "OXT", "GLY", "A", 4, 1.0, -1.0, 0.0),
  pdbAtom(11, "CA", "ALA", "A", 9, 3.0, 0.0, 0.0),
  pdbAtom(12, "CA", "ALA", "A", 10, 10.0, 0.0, 0.0),
];

function runPy(script, args) {
  const res = spawnSync(PYTHON_BIN, ["-", "stdin", ...args], {
    input: script,
    encoding: "utf8",
    timeout: 30_000,
  });
  assert.equal(res.status, 0, res.stderr);
  return JSON.parse(res.stdout.trim().split(/\r?\n/).pop());
}

test("D6 validateMolViewEvent accepts well-formed events and rejects garbage", () => {
  const pick = mv.validateMolViewEvent({ source: "magnolia.mol", type: "pick", atom: ATOM_A });
  assert.deepEqual(pick, { type: "pick", atom: ATOM_A });

  const meas = mv.validateMolViewEvent({
    source: "magnolia.mol",
    type: "measurement",
    mode: "distance",
    atoms: [ATOM_A, ATOM_B],
    value: 5.0,
    unit: "angstrom",
  });
  assert.equal(meas.type, "measurement");
  assert.equal(meas.value, 5.0);

  const vic = mv.validateMolViewEvent({
    source: "magnolia.mol",
    type: "vicinity",
    vicinity: { resi: 42, chain: "A", radius: 5 },
    atomCount: 17,
  });
  assert.equal(vic.atomCount, 17);
  assert.equal(mv.validateMolViewEvent({ source: "magnolia.mol", type: "cleared" }).type, "cleared");

  const bad = [
    null,
    undefined,
    "pick",
    42,
    {},
    { source: "evil", type: "cleared" },
    { source: "magnolia.mol", type: "unknown" },
    { source: "magnolia.mol", type: "pick", atom: { ...ATOM_A, index: -1 } },
    { source: "magnolia.mol", type: "pick", atom: { ...ATOM_A, atom: "x".repeat(40) } },
    { source: "magnolia.mol", type: "pick", atom: { ...ATOM_A, resi: 1.5 } },
    { source: "magnolia.mol", type: "measurement", mode: "distance", atoms: [ATOM_A], value: 1, unit: "angstrom" },
    { source: "magnolia.mol", type: "measurement", mode: "angle", atoms: [ATOM_A, ATOM_B], value: 90, unit: "degree" },
    { source: "magnolia.mol", type: "measurement", mode: "distance", atoms: [ATOM_A, ATOM_B], value: NaN, unit: "angstrom" },
    { source: "magnolia.mol", type: "measurement", mode: "distance", atoms: [ATOM_A, ATOM_B], value: 5, unit: "degree" },
    { source: "magnolia.mol", type: "vicinity", vicinity: { resi: 1, chain: "A", radius: 500 }, atomCount: 1 },
    { source: "magnolia.mol", type: "vicinity", vicinity: { resi: 1, chain: "A", radius: 5 }, atomCount: -2 },
  ];
  for (const b of bad) {
    assert.equal(mv.validateMolViewEvent(b), null, JSON.stringify(b));
  }
});

test("D6 validateMolViewCommand whitelists declarative commands only", () => {
  assert.deepEqual(mv.validateMolViewCommand({ kind: "clear_vicinity" }), { kind: "clear_vicinity" });
  assert.equal(
    mv.validateMolViewCommand({ kind: "style", styleMode: "stick", colorScheme: "element" }).kind,
    "style",
  );
  assert.equal(mv.validateMolViewCommand({ kind: "pick_mode", mode: "dihedral" }).mode, "dihedral");
  assert.equal(mv.validateMolViewCommand({ kind: "focus", resi: 42, chain: "B" }).resi, 42);
  const meas = mv.validateMolViewCommand({
    kind: "measure",
    mode: "dihedral",
    atoms: [ATOM_A, ATOM_B, ATOM_C, ATOM_D],
    value: 90,
    unit: "degree",
  });
  assert.equal(meas.atoms.length, 4);

  for (const bad of [
    { kind: "eval", code: "parent.approveGoalStep()" },
    { kind: "style", styleMode: "cartoon;alert(1)", colorScheme: "chain" },
    { kind: "style", styleMode: "stick", colorScheme: "magenta" },
    { kind: "pick_mode", mode: "delete" },
    { kind: "focus", resi: "42", chain: "A" },
    { kind: "vicinity", vicinity: { resi: 1, chain: "A", radius: -3 } },
    { kind: "measure", mode: "distance", atoms: [ATOM_A, ATOM_B, ATOM_C], value: 1, unit: "angstrom" },
    { kind: "measure", mode: "angle", atoms: [ATOM_A, ATOM_B, ATOM_C], value: Infinity, unit: "degree" },
  ]) {
    assert.equal(mv.validateMolViewCommand(bad), null, JSON.stringify(bad));
  }
});

test("D6 measurement and chat labels are exact and plain text", () => {
  const label = mv.measurementLabel({ mode: "distance", atoms: [ATOM_A, ATOM_B], value: 5 });
  assert.equal(label, "d(A:1 CA, A:2 CA) = 5.00 Å");
  const angle = mv.measurementLabel({ mode: "angle", atoms: [ATOM_A, ATOM_B, ATOM_C], value: 90 });
  assert.equal(angle, "θ(A:1 CA, A:2 CA, A:3 N) = 90.00 °");
  const chat = mv.molEventChatText(
    { type: "measurement", mode: "distance", atoms: [ATOM_A, ATOM_B], value: 5, unit: "angstrom" },
    "pose.pdb",
  );
  assert.equal(chat, "Measured d(A:1 CA, A:2 CA) = 5.00 Å in pose.pdb.");
  const pickChat = mv.molEventChatText({ type: "pick", atom: ATOM_A }, "");
  assert.match(pickChat, /Selected atom A:1 CA/);
});

test("D6 sandboxed HTML has the interactive toolbar and no eval/innerHTML", () => {
  const html = artifacts.buildSandboxedMolHtml({
    script3dmol: "window.$3Dmol={createViewer:function(){return {};}};",
    structureText: "ATOM\n",
    format: "pdb",
    label: "x</script><script>alert(1)</script>.pdb",
    styleMode: "cartoon",
    colorScheme: "chain",
    pickMode: "distance",
    vicinity: { resi: 42, chain: "A", radius: 5 },
  });
  assert.match(html, /default-src 'none'/);
  assert.match(html, /connect-src 'none'/);
  for (const id of ["mode-select", "mode-distance", "mode-angle", "mode-dihedral", "vic-resi", "vic-chain", "vic-radius", "vic-apply", "clear-btn"]) {
    assert.ok(html.includes(`id="${id}"`), id);
  }
  assert.ok(html.includes("viewer.setClickable({}, true"));
  assert.ok(html.includes("source = 'magnolia.mol'"));
  assert.ok(html.includes("magnolia.mol.host"));
  assert.ok(html.includes("within: { distance:"));
  assert.doesNotMatch(html, /\beval\s*\(/);
  assert.doesNotMatch(html, /innerHTML/);
  assert.doesNotMatch(html, /<script[^>]+src=/i);
  assert.ok(html.includes("\\u003c/script\\u003e"));
  // Initial vicinity + pick mode are serialized into the config, not code.
  assert.ok(html.includes('"resi":42'));
  assert.ok(html.includes('"pickMode":"distance"'));
  // Invalid vicinity is dropped, invalid pick mode falls back to select.
  const safe = artifacts.buildSandboxedMolHtml({
    script3dmol: "",
    structureText: "ATOM\n",
    format: "pdb",
    label: "x",
    styleMode: "cartoon",
    colorScheme: "chain",
    pickMode: "bogus",
    vicinity: { resi: 1, chain: "A", radius: 900 },
  });
  assert.ok(safe.includes('"pickMode":"select"'));
  assert.ok(safe.includes('"vicinity":null'));
});

test("D6 Python geometry probe computes exact distance, angle, dihedral, vicinity", () => {
  const root = mkdtempSync(join(tmpdir(), "magnolia-d6-geo-"));
  try {
    writeFileSync(join(root, "test.pdb"), PDB_LINES.join("\n") + "\nEND\n");
    const run = (op, selectors) => runPy(mv.MOL_GEOMETRY_PY, [root, "test.pdb", op, JSON.stringify(selectors)]);

    const d = run("distance", [
      { chain: "A", resi: 1, atom: "CA" },
      { chain: "A", resi: 2, atom: "CA" },
    ]);
    assert.equal(d.ok, true);
    assert.equal(d.value, 5.0);
    assert.equal(d.unit, "angstrom");
    assert.deepEqual(d.atoms[0], ATOM_A);

    const a = run("angle", [{ index: 2 }, { index: 3 }, { index: 4 }]);
    assert.equal(a.value, 90.0);

    const dih = run("dihedral", [{ index: 5 }, { index: 6 }, { index: 7 }, { index: 8 }]);
    assert.equal(dih.value, 90.0);
    const trans = run("dihedral", [{ index: 5 }, { index: 6 }, { index: 7 }, { index: 9 }]);
    assert.equal(trans.value, 180.0);

    // Vicinity of A:1 (origin) radius 5: all atoms except A:1 itself and A:10 (10 A away).
    const vic = run("vicinity", { chain: "A", resi: 1, radius: 5 });
    assert.equal(vic.ok, true);
    assert.equal(vic.atomCount, 10);
    assert.ok(vic.residues.includes("A:9"));
    assert.ok(!vic.residues.includes("A:10"));
    // Two coincident atoms sit exactly at the origin (A:3 CB and A:4 CA).
    const tight = run("vicinity", { chain: "A", resi: 1, radius: 0.5 });
    assert.equal(tight.atomCount, 2);

    assert.equal(run("distance", [{ chain: "A", resi: 99, atom: "CA" }, { index: 0 }]).ok, false);
    const escape = runPy(mv.MOL_GEOMETRY_PY, [root, "../escape.pdb", "distance", "[]"]);
    assert.equal(escape.ok, false);
    assert.match(escape.message, /escapes/);
    // ASCII-only probe (Windows-safe, no encoding surprises).
    assert.equal(/^[\x00-\x7f]*$/.test(mv.MOL_GEOMETRY_PY), true);
    assert.equal(/^[\x00-\x7f]*$/.test(mv.MOL_VIEW_TAIL_PY), true);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("D6 command-channel tail probe reads complete lines and tracks offsets", () => {
  const root = mkdtempSync(join(tmpdir(), "magnolia-d6-tail-"));
  try {
    const rel = ".magnolia/desktop/mol-view-commands.jsonl";
    const file = join(root, rel);
    mkdirSync(dirname(file), { recursive: true });
    const missing = runPy(mv.MOL_VIEW_TAIL_PY, [root, rel, "0"]);
    assert.deepEqual(missing, { offset: 0, commands: [] });

    const line1 = JSON.stringify({ kind: "clear_vicinity" }) + "\n";
    writeFileSync(file, line1);
    const first = runPy(mv.MOL_VIEW_TAIL_PY, [root, rel, "0"]);
    assert.equal(first.commands.length, 1);
    assert.equal(first.offset, Buffer.byteLength(line1));

    // Partial trailing line is not consumed yet.
    writeFileSync(file, line1 + '{"kind":"focus"');
    const partial = runPy(mv.MOL_VIEW_TAIL_PY, [root, rel, String(first.offset)]);
    assert.equal(partial.commands.length, 0);
    assert.equal(partial.offset, first.offset);

    const line2 = JSON.stringify({ kind: "focus", resi: 7, chain: "A" }) + "\n";
    writeFileSync(file, line1 + line2);
    const second = runPy(mv.MOL_VIEW_TAIL_PY, [root, rel, String(first.offset)]);
    assert.equal(second.commands.length, 1);
    assert.equal(second.commands[0].resi, 7);
    assert.equal(mv.validateMolViewCommand(second.commands[0]).kind, "focus");

    // Truncated file (offset beyond size) resets to the beginning.
    const reset = runPy(mv.MOL_VIEW_TAIL_PY, [root, rel, "999999"]);
    assert.equal(reset.commands.length, 2);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("D6 lane paths resolve through symlinked project stores (B1)", () => {
  const root = mkdtempSync(join(tmpdir(), "magnolia-d6-lane-"));
  const outside = mkdtempSync(join(tmpdir(), "magnolia-d6-lane-outside-"));
  const secretDir = mkdtempSync(join(tmpdir(), "magnolia-d6-lane-secret-"));
  try {
    writeFileSync(join(outside, "test.pdb"), PDB_LINES.join("\n") + "\nEND\n");
    writeFileSync(join(secretDir, "secret.pdb"), PDB_LINES.join("\n") + "\nEND\n");
    mkdirSync(join(root, "opencode_cc_mem", "projects"), { recursive: true });
    symlinkSync(outside, join(root, "opencode_cc_mem", "projects", "xiulian"));
    const selectors = [
      { chain: "A", resi: 1, atom: "CA" },
      { chain: "A", resi: 2, atom: "CA" },
    ];
    const viaShort = runPy(mv.MOL_GEOMETRY_PY, [root, "projects/xiulian/test.pdb", "distance", JSON.stringify(selectors)]);
    assert.equal(viaShort.ok, true);
    assert.equal(viaShort.value, 5.0);
    const viaLong = runPy(mv.MOL_GEOMETRY_PY, [root, "opencode_cc_mem/projects/xiulian/test.pdb", "distance", JSON.stringify(selectors)]);
    assert.equal(viaLong.ok, true);

    // A symlink inside the lane that points outside the lane must still fail.
    symlinkSync(join(secretDir, "secret.pdb"), join(outside, "escape-link.pdb"));
    const escaped = runPy(mv.MOL_GEOMETRY_PY, [root, "projects/xiulian/escape-link.pdb", "distance", JSON.stringify(selectors)]);
    assert.equal(escaped.ok, false);
    assert.match(escaped.message, /escapes lane root/);

    const unknown = runPy(mv.MOL_GEOMETRY_PY, [root, "projects/nope/test.pdb", "distance", JSON.stringify(selectors)]);
    assert.equal(unknown.ok, false);
    assert.match(unknown.message, /unknown lane/);
  } finally {
    rmSync(root, { recursive: true, force: true });
    rmSync(outside, { recursive: true, force: true });
    rmSync(secretDir, { recursive: true, force: true });
  }
});

test("D6 blank or omitted chain is a wildcard (B2)", () => {
  const root = mkdtempSync(join(tmpdir(), "magnolia-d6-chain-"));
  try {
    writeFileSync(join(root, "test.pdb"), PDB_LINES.join("\n") + "\nEND\n");
    const noChain = runPy(mv.MOL_GEOMETRY_PY, [
      root,
      "test.pdb",
      "distance",
      JSON.stringify([{ resi: 1, atom: "CA" }, { resi: 2, atom: "CA" }]),
    ]);
    assert.equal(noChain.ok, true);
    assert.equal(noChain.value, 5.0);
    const emptyChain = runPy(mv.MOL_GEOMETRY_PY, [
      root,
      "test.pdb",
      "distance",
      JSON.stringify([
        { chain: "", resi: 1, atom: "CA" },
        { chain: "", resi: 2, atom: "CA" },
      ]),
    ]);
    assert.equal(emptyChain.ok, true);
    const vic = runPy(mv.MOL_GEOMETRY_PY, [root, "test.pdb", "vicinity", JSON.stringify({ resi: 1, radius: 5 })]);
    assert.equal(vic.ok, true);
    assert.equal(vic.atomCount, 10);
    // A real but wrong chain still fails (wildcard is not "ignore chain").
    const wrong = runPy(mv.MOL_GEOMETRY_PY, [
      root,
      "test.pdb",
      "vicinity",
      JSON.stringify({ chain: "B", resi: 1, radius: 5 }),
    ]);
    assert.equal(wrong.ok, false);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("D6 tail probe EOF sentinel skips prior-session history (B3)", () => {
  const root = mkdtempSync(join(tmpdir(), "magnolia-d6-eof-"));
  try {
    const rel = ".magnolia/desktop/mol-view-commands.jsonl";
    const file = join(root, rel);
    mkdirSync(dirname(file), { recursive: true });
    const old = JSON.stringify({ kind: "clear_vicinity" }) + "\n";
    writeFileSync(file, old);
    const eof = runPy(mv.MOL_VIEW_TAIL_PY, [root, rel, "-1"]);
    assert.equal(eof.offset, Buffer.byteLength(old));
    assert.equal(eof.commands.length, 0);
    writeFileSync(file, old + JSON.stringify({ kind: "focus", resi: 3, chain: "A" }) + "\n");
    const next = runPy(mv.MOL_VIEW_TAIL_PY, [root, rel, String(eof.offset)]);
    assert.equal(next.commands.length, 1);
    assert.equal(next.commands[0].resi, 3);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("D6 server plugin tool measures exactly and appends declarative commands", async () => {
  const root = mkdtempSync(join(tmpdir(), "magnolia-d6-tool-"));
  try {
    writeFileSync(join(root, "test.pdb"), PDB_LINES.join("\n") + "\nEND\n");
    let registered = null;
    const ctx = {
      options: { repoRoot: root, pythonBin: PYTHON_BIN },
      tool: {
        transform: async (cb) => {
          cb({ add: (tool) => { registered = tool; } });
          return { dispose: async () => {} };
        },
      },
    };
    serverPlugin.setup(ctx);
    await new Promise((r) => setImmediate(r));
    assert.ok(registered, "magnolia_view_structure registered");
    assert.equal(registered.name, "magnolia_view_structure");

    const dist = await registered.execute(
      {
        path: "test.pdb",
        action: "measure_distance",
        atoms: [
          { chain: "A", resi: 1, atom: "CA" },
          { chain: "A", resi: 2, atom: "CA" },
        ],
      },
      { signal: new AbortController().signal },
    );
    assert.match(dist.content, /d\(A:1 CA, A:2 CA\) = 5\.00 Å/);

    const angle = await registered.execute(
      { path: "test.pdb", action: "measure_angle", atoms: [{ index: 2 }, { index: 3 }, { index: 4 }] },
      { signal: new AbortController().signal },
    );
    assert.match(angle.content, /90\.00 °/);

    const vic = await registered.execute(
      { path: "test.pdb", action: "show_vicinity", resi: 1, chain: "A", radius: 5 },
      { signal: new AbortController().signal },
    );
    assert.match(vic.content, /10 atoms within 5 Å of A:1/);

    await registered.execute(
      { path: "test.pdb", action: "set_style", styleMode: "stick", colorScheme: "element" },
      { signal: new AbortController().signal },
    );
    const bad = await registered.execute(
      { path: "test.pdb", action: "measure_distance", atoms: [{ index: 0 }] },
      { signal: new AbortController().signal },
    );
    assert.match(bad.content, /ERROR/);
    const nonObject = await registered.execute(
      { path: "test.pdb", action: "measure_distance", atoms: [null, { index: 0 }] },
      { signal: new AbortController().signal },
    );
    assert.match(nonObject.content, /selector objects/);
    const missing = await registered.execute(
      { path: "test.pdb", action: "measure_distance", atoms: [{ chain: "A", resi: 99, atom: "CA" }, { index: 0 }] },
      { signal: new AbortController().signal },
    );
    assert.match(missing.content, /ERROR: no atom matching/);

    const commands = readFileSync(join(root, mv.MOL_VIEW_COMMANDS_RELPATH), "utf8")
      .trim()
      .split("\n")
      .map((l) => JSON.parse(l));
    assert.equal(commands.length, 4);
    assert.deepEqual(commands.map((c) => c.kind), ["measure", "measure", "vicinity", "style"]);
    for (const c of commands) {
      assert.ok(mv.validateMolViewCommand(c), JSON.stringify(c));
    }
    assert.equal(commands[0].value, 5.0);
    assert.equal(commands[1].value, 90.0);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("D6 viewer state folds events and commands into replayable overlays", () => {
  const empty = mv.emptyMolViewerState();
  assert.equal(empty.overlays.length, 0);

  const measurement = {
    type: "measurement",
    mode: "distance",
    atoms: [ATOM_A, ATOM_B],
    value: 5.0,
    unit: "angstrom",
  };
  let state = mv.applyMolViewerEvent(empty, measurement);
  assert.equal(state.events.length, 1);
  assert.equal(state.overlays.length, 1);
  assert.equal(state.overlays[0].kind, "measure");
  assert.equal(state.overlays[0].value, 5.0);

  const vicinity = {
    type: "vicinity",
    vicinity: { resi: 42, chain: "A", radius: 5 },
    atomCount: 17,
  };
  state = mv.applyMolViewerEvent(state, vicinity);
  assert.equal(state.overlays.length, 2);
  assert.equal(state.overlays[1].kind, "vicinity");

  const picked = mv.applyMolViewerEvent(state, { type: "pick", atom: ATOM_C });
  assert.equal(picked.events.length, 3);
  assert.equal(picked.overlays.length, 3); // pick is a replayable select overlay
  assert.equal(picked.overlays[2].kind, "select");

  // Picking the same atom again toggles it off.
  const toggled = mv.applyMolViewerEvent(picked, { type: "pick", atom: ATOM_C });
  assert.equal(toggled.events.length, 2);
  assert.equal(toggled.overlays.length, 2);
  assert.equal(toggled.overlays.some((c) => c.kind === "select"), false);

  const selectCmd = mv.validateMolViewCommand({ kind: "select", atom: ATOM_A });
  assert.equal(selectCmd.kind, "select");
  const deselectCmd = mv.validateMolViewCommand({ kind: "deselect", atom: ATOM_A });
  assert.equal(deselectCmd.kind, "deselect");

  const cleared = mv.applyMolViewerEvent(picked, { type: "cleared" });
  assert.equal(cleared.events.length, 0);
  assert.equal(cleared.overlays.length, 0);

  const styled = mv.applyMolViewerCommand(empty, {
    kind: "style",
    styleMode: "stick",
    colorScheme: "element",
  });
  assert.equal(styled.styleMode, "stick");
  assert.equal(styled.colorScheme, "element");
  assert.equal(styled.overlays.length, 0);

  const withVic = mv.applyMolViewerCommand(styled, {
    kind: "vicinity",
    vicinity: { resi: 7, chain: "B", radius: 4 },
  });
  assert.equal(withVic.overlays.length, 1);
  const clearedVic = mv.applyMolViewerCommand(withVic, { kind: "clear_vicinity" });
  assert.equal(clearedVic.overlays.length, 0);
});

test("D6 buildSandboxedMolHtml embeds and filters initial commands", () => {
  const script3dmol = "window.$3Dmol = { createViewer: function(){ return {}; } };";
  const html = artifacts.buildSandboxedMolHtml({
    script3dmol,
    structureText: PDB_LINES.join("\n") + "\nEND\n",
    format: "pdb",
    label: "persist.pdb",
    styleMode: "cartoon",
    colorScheme: "chain",
    initialCommands: [
      {
        kind: "measure",
        mode: "distance",
        atoms: [ATOM_A, ATOM_B],
        value: 5.0,
        unit: "angstrom",
      },
      { kind: "vicinity", vicinity: { resi: 1, chain: "A", radius: 5 } },
      { kind: "select", atom: ATOM_A },
      { kind: "bogus" },
    ],
  });
  assert.ok(html.includes('"initialCommands"'), "initialCommands not embedded");
  assert.ok(html.includes('"kind":"select"'), "select command not embedded");
  assert.ok(html.includes("data-initial-commands"), "replay marker missing");
  assert.ok(html.includes("applyCommand(cfg.initialCommands[ic])"), "replay loop missing");
  assert.ok(!html.includes('"bogus"'), "invalid command reached the iframe");
});

test("D6 click handling accepts atoms without a residue (SDF)", () => {
  const html = artifacts.buildSandboxedMolHtml({
    script3dmol: "window.$3Dmol = { createViewer: function(){ return {}; } };",
    structureText: "fake\n  test\n\n  1  0  0  0  0  0  0  0  0  0  0  0\nM  END\n",
    format: "sdf",
    label: "ligand.sdf",
    styleMode: "ball_stick",
    colorScheme: "element",
  });
  assert.ok(
    html.includes("typeof a.index !== 'number'"),
    "index-based click guard missing; SDF atoms have no resi",
  );
  assert.ok(
    !html.includes("typeof a.resi !== 'number'"),
    "residue-only click guard still present",
  );
  assert.ok(
    html.includes("Number.isSafeInteger(a.resi) ? { resi: a.resi } : { index: a.index }"),
    "SDF select fallback missing",
  );
});

test("D6 headless Chromium renders the interactive viewer with WebGL", (t) => {
  const candidates = [
    process.env.CHROMIUM_BIN,
    "/usr/bin/google-chrome",
    "/usr/bin/google-chrome-stable",
    "/usr/bin/chromium-browser",
    "/usr/bin/chromium",
    "/snap/bin/chromium",
  ];
  // A broken Ubuntu snap shim answers --version but cannot read files outside
  // $HOME; ignore anything that fails the version probe.
  const chromium = candidates.find((p) => {
    if (!p || !existsSync(p)) return false;
    const probe = spawnSync(p, ["--version"], { encoding: "utf8", timeout: 15_000 });
    return probe.status === 0 && /chrom/i.test(probe.stdout || "");
  });
  if (!chromium) {
    if (process.env.MAGNOLIA_REQUIRE_CHROMIUM === "1") {
      assert.fail("MAGNOLIA_REQUIRE_CHROMIUM=1 but no runnable Chromium was found");
    }
    t.skip("no runnable Chromium binary; set CHROMIUM_BIN to enable the WebGL smoke test");
    return;
  }

  // Under $HOME so a working snap Chromium can read the file too.
  const root = mkdtempSync(join(homedir(), ".magnolia-d6-webgl-"));
  try {
    const script3dmol = readFileSync(resolve(PLUGIN_ROOT, "assets", "3Dmol-min.js"), "utf8");
    const html = artifacts.buildSandboxedMolHtml({
      script3dmol,
      structureText: PDB_LINES.join("\n") + "\nEND\n",
      format: "pdb",
      label: "webgl-smoke.pdb",
      styleMode: "cartoon",
      colorScheme: "chain",
      vicinity: { resi: 1, chain: "A", radius: 5 },
      initialCommands: [
        { kind: "vicinity", vicinity: { resi: 1, chain: "A", radius: 5 } },
        {
          kind: "measure",
          mode: "distance",
          atoms: [ATOM_A, ATOM_B],
          value: 5.0,
          unit: "angstrom",
        },
        { kind: "select", atom: ATOM_A },
        { kind: "deselect", atom: ATOM_A },
        // No such residue: the replay must not zoom to an empty selection.
        { kind: "focus", resi: 9999, chain: "Z" },
      ],
    });
    const file = join(root, "viewer.html");
    writeFileSync(file, html);
    const res = spawnSync(
      chromium,
      [
        "--headless=new",
        "--no-sandbox",
        "--disable-dev-shm-usage",
        "--use-angle=swiftshader",
        "--enable-unsafe-swiftshader",
        "--virtual-time-budget=20000",
        "--dump-dom",
        `file://${file}`,
      ],
      { encoding: "utf8", timeout: 90_000, maxBuffer: 32 * 1024 * 1024 },
    );
    const dom = res.stdout || "";
    assert.ok(dom.includes("<canvas"), `no canvas rendered; stderr: ${(res.stderr || "").slice(-800)}`);
    // The #err overlay stays empty unless the viewer threw; the script source
    // itself contains the error strings, so match the element, not the text.
    assert.ok(
      dom.includes('<div id="err"></div>'),
      "viewer error overlay is not empty: " + (dom.match(/<div id="err"[^>]*>[^<]*/)?.[0] ?? "missing"),
    );
    assert.ok(dom.includes('id="mode-dihedral"'), "toolbar missing");
    assert.ok(dom.includes("vicinity: pick") || dom.includes("click an atom"), "status line missing");
    assert.ok(
      dom.includes('data-initial-commands="5"'),
      "persisted measure + vicinity + select + deselect + unknown-residue focus were not replayed",
    );
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});
