import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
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

test("D6 MolViewCommandQueue is bounded FIFO", () => {
  const q = new mv.MolViewCommandQueue();
  for (let i = 0; i < 40; i += 1) q.push({ kind: "focus", resi: i, chain: "A" });
  assert.equal(q.size, 32);
  const drained = q.drain();
  assert.equal(drained.length, 32);
  assert.equal(drained[0].resi, 8);
  assert.equal(drained[31].resi, 39);
  assert.equal(q.size, 0);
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

test("D6 headless Chromium renders the interactive viewer with WebGL", () => {
  const chromium = [
    process.env.CHROMIUM_BIN,
    "/usr/bin/google-chrome",
    "/usr/bin/google-chrome-stable",
    "/usr/bin/chromium-browser",
    "/usr/bin/chromium",
    "/snap/bin/chromium",
  ].find((p) => p && existsSync(p));
  assert.ok(chromium, "a Chromium binary is required for the WebGL smoke test");

  const root = mkdtempSync(join(tmpdir(), "magnolia-d6-webgl-"));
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
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});
