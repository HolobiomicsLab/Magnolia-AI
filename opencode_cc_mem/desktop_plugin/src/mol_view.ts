/**
 * D6: interactive 3Dmol picking / measurement / vicinity types, the validators
 * for both postMessage directions (untrusted iframe <-> host), and the exact
 * Python geometry probe behind the `magnolia_view_structure` tool.
 *
 * Everything here is dependency-light and unit-testable from dist/ without a
 * browser. The iframe document (artifacts.ts) carries its own inline copy of
 * the event field rules; this module is the host-side source of truth.
 */
import {
  buildTargetCommand,
  type BridgeTarget,
  type CommandSpec,
} from "./bridge.js";
import {
  assertSafeRelPath,
  type MolColorScheme,
  type MolStyleMode,
} from "./artifacts.js";

export type MolPickMode = "select" | "distance" | "angle" | "dihedral";
export type MolMeasureMode = Exclude<MolPickMode, "select">;
export type MolMeasureUnit = "angstrom" | "degree";

export const MOL_PICK_MODES: readonly MolPickMode[] = [
  "select",
  "distance",
  "angle",
  "dihedral",
];
export const MOL_STYLE_MODES: readonly MolStyleMode[] = [
  "cartoon",
  "stick",
  "ball_stick",
  "sphere",
  "line",
  "surface",
];
export const MOL_COLOR_SCHEMES: readonly MolColorScheme[] = [
  "chain",
  "spectrum",
  "element",
  "ss",
  "bfactor",
];

export interface MolAtomRef {
  readonly index: number;
  readonly serial: number;
  readonly chain: string;
  readonly resi: number;
  readonly resn: string;
  readonly atom: string;
}

export interface MolVicinity {
  readonly resi: number;
  readonly chain: string;
  readonly radius: number;
}

/** iframe -> host events (untrusted until validated). */
export type MolViewEvent =
  | { readonly type: "pick"; readonly atom: MolAtomRef }
  | {
      readonly type: "measurement";
      readonly mode: MolMeasureMode;
      readonly atoms: readonly MolAtomRef[];
      readonly value: number;
      readonly unit: MolMeasureUnit;
    }
  | {
      readonly type: "vicinity";
      readonly vicinity: MolVicinity;
      readonly atomCount: number;
    }
  | { readonly type: "cleared" };

/** host/tool -> iframe or options commands (whitelist only, no eval). */
export type MolViewCommand =
  | {
      readonly kind: "style";
      readonly styleMode: MolStyleMode;
      readonly colorScheme: MolColorScheme;
    }
  | { readonly kind: "vicinity"; readonly vicinity: MolVicinity }
  | { readonly kind: "clear_vicinity" }
  | { readonly kind: "focus"; readonly resi: number; readonly chain: string }
  | { readonly kind: "pick_mode"; readonly mode: MolPickMode }
  | {
      readonly kind: "measure";
      readonly mode: MolMeasureMode;
      readonly atoms: readonly MolAtomRef[];
      readonly value: number;
      readonly unit: MolMeasureUnit;
    };

const MAX_ATOM_FIELD = 12;
const MAX_CHAIN = 4;
const MAX_MEASURE_ATOMS = 4;
const MAX_QUEUE = 32;

function isRecord(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

function isInt(v: unknown): v is number {
  return typeof v === "number" && Number.isSafeInteger(v) && Math.abs(v) <= 1e7;
}

function isFiniteNumber(v: unknown): v is number {
  return typeof v === "number" && Number.isFinite(v) && Math.abs(v) <= 1e7;
}

function isShortString(v: unknown, max: number): v is string {
  return typeof v === "string" && v.length <= max;
}

function parseAtomRef(v: unknown): MolAtomRef | null {
  if (!isRecord(v)) return null;
  if (!isInt(v.index) || v.index < 0) return null;
  if (!isInt(v.serial)) return null;
  if (!isShortString(v.chain, MAX_CHAIN)) return null;
  if (!isInt(v.resi)) return null;
  if (!isShortString(v.resn, MAX_ATOM_FIELD)) return null;
  if (!isShortString(v.atom, MAX_ATOM_FIELD) || v.atom.length === 0) return null;
  return {
    index: v.index,
    serial: v.serial,
    chain: v.chain,
    resi: v.resi,
    resn: v.resn,
    atom: v.atom,
  };
}

function parseVicinity(v: unknown): MolVicinity | null {
  if (!isRecord(v)) return null;
  if (!isInt(v.resi)) return null;
  if (!isShortString(v.chain, MAX_CHAIN)) return null;
  if (!isFiniteNumber(v.radius) || v.radius <= 0 || v.radius > 50) return null;
  return { resi: v.resi, chain: v.chain, radius: v.radius };
}

function parseMeasureAtoms(
  v: unknown,
  mode: MolMeasureMode,
): readonly MolAtomRef[] | null {
  if (!Array.isArray(v)) return null;
  const needed = mode === "distance" ? 2 : mode === "angle" ? 3 : 4;
  if (v.length !== needed || v.length > MAX_MEASURE_ATOMS) return null;
  const out: MolAtomRef[] = [];
  for (const item of v) {
    const ref = parseAtomRef(item);
    if (!ref) return null;
    out.push(ref);
  }
  return out;
}

function isMeasureMode(v: unknown): v is MolMeasureMode {
  return v === "distance" || v === "angle" || v === "dihedral";
}

/** Validate an untrusted postMessage payload from the sandboxed iframe. */
export function validateMolViewEvent(raw: unknown): MolViewEvent | null {
  if (!isRecord(raw) || raw.source !== "magnolia.mol") return null;
  if (raw.type === "cleared") return { type: "cleared" };
  if (raw.type === "pick") {
    const atom = parseAtomRef(raw.atom);
    return atom ? { type: "pick", atom } : null;
  }
  if (raw.type === "measurement") {
    if (!isMeasureMode(raw.mode)) return null;
    const atoms = parseMeasureAtoms(raw.atoms, raw.mode);
    if (!atoms) return null;
    if (!isFiniteNumber(raw.value)) return null;
    const unit = raw.mode === "distance" ? "angstrom" : "degree";
    if (raw.unit !== unit) return null;
    return { type: "measurement", mode: raw.mode, atoms, value: raw.value, unit };
  }
  if (raw.type === "vicinity") {
    const vicinity = parseVicinity(raw.vicinity);
    if (!vicinity) return null;
    if (!isInt(raw.atomCount) || raw.atomCount < 0) return null;
    return { type: "vicinity", vicinity, atomCount: raw.atomCount };
  }
  return null;
}

/** Validate a declarative view command (tool result or host dispatch). */
export function validateMolViewCommand(raw: unknown): MolViewCommand | null {
  if (!isRecord(raw)) return null;
  if (raw.kind === "clear_vicinity") return { kind: "clear_vicinity" };
  if (raw.kind === "style") {
    if (!MOL_STYLE_MODES.includes(raw.styleMode as MolStyleMode)) return null;
    if (!MOL_COLOR_SCHEMES.includes(raw.colorScheme as MolColorScheme)) return null;
    return {
      kind: "style",
      styleMode: raw.styleMode as MolStyleMode,
      colorScheme: raw.colorScheme as MolColorScheme,
    };
  }
  if (raw.kind === "vicinity") {
    const vicinity = parseVicinity(raw.vicinity);
    return vicinity ? { kind: "vicinity", vicinity } : null;
  }
  if (raw.kind === "focus") {
    if (!isInt(raw.resi)) return null;
    if (!isShortString(raw.chain, MAX_CHAIN)) return null;
    return { kind: "focus", resi: raw.resi, chain: raw.chain };
  }
  if (raw.kind === "pick_mode") {
    if (!MOL_PICK_MODES.includes(raw.mode as MolPickMode)) return null;
    return { kind: "pick_mode", mode: raw.mode as MolPickMode };
  }
  if (raw.kind === "measure") {
    if (!isMeasureMode(raw.mode)) return null;
    const atoms = parseMeasureAtoms(raw.atoms, raw.mode);
    if (!atoms) return null;
    if (!isFiniteNumber(raw.value)) return null;
    const unit = raw.mode === "distance" ? "angstrom" : "degree";
    if (raw.unit !== unit) return null;
    return { kind: "measure", mode: raw.mode, atoms, value: raw.value, unit };
  }
  return null;
}

export function atomRefName(ref: MolAtomRef): string {
  const chain = ref.chain || "-";
  return `${chain}:${ref.resi} ${ref.atom}`;
}

export function measurementLabel(ev: {
  readonly mode: MolMeasureMode;
  readonly atoms: readonly MolAtomRef[];
  readonly value: number;
}): string {
  const symbol = ev.mode === "distance" ? "d" : ev.mode === "angle" ? "θ" : "φ";
  const unit = ev.mode === "distance" ? "Å" : "°";
  const names = ev.atoms.map(atomRefName).join(", ");
  return `${symbol}(${names}) = ${ev.value.toFixed(2)} ${unit}`;
}

export function vicinityLabel(ev: {
  readonly vicinity: MolVicinity;
  readonly atomCount: number;
}): string {
  const chain = ev.vicinity.chain || "-";
  return `${ev.atomCount} atoms within ${ev.vicinity.radius} Å of ${chain}:${ev.vicinity.resi}`;
}

/** Plain-text composer insertion for a validated viewer event. */
export function molEventChatText(ev: MolViewEvent, fileLabel: string): string {
  const file = fileLabel ? ` in ${fileLabel}` : "";
  if (ev.type === "pick") {
    const a = ev.atom;
    return `Selected atom ${atomRefName(a)} (${a.resn}, atom index ${a.index})${file}.`;
  }
  if (ev.type === "measurement") {
    return `Measured ${measurementLabel(ev)}${file}.`;
  }
  if (ev.type === "vicinity") {
    return `Vicinity filter: ${vicinityLabel(ev)}${file}.`;
  }
  return `Cleared all measurements and labels${file}.`;
}

/** Bounded FIFO for main-process -> renderer declarative view commands. */
export class MolViewCommandQueue {
  private items: MolViewCommand[] = [];

  push(cmd: MolViewCommand): void {
    if (this.items.length >= MAX_QUEUE) this.items.shift();
    this.items.push(cmd);
  }

  drain(): MolViewCommand[] {
    const out = this.items;
    this.items = [];
    return out;
  }

  get size(): number {
    return this.items.length;
  }
}

/**
 * Exact geometry probe (distance / angle / dihedral / vicinity) for PDB and
 * SDF files. ASCII-only; prints one JSON line. Selectors are atom objects:
 * {index} (0-based file order), {serial}, or {chain, resi, atom} for PDB.
 */
const MOL_GEOMETRY_LINES = [
  "import json, math, os, sys",
  "",
  "def emit(obj):",
  "    print(json.dumps(obj))",
  "    sys.exit(0)",
  "",
  "def fail(msg):",
  "    emit({'ok': False, 'message': msg})",
  "",
  "def parse_pdb(path):",
  "    atoms = []",
  "    with open(path, 'r', errors='replace') as fh:",
  "        for line in fh:",
  "            rec = line[0:6].strip()",
  "            if rec not in ('ATOM', 'HETATM'):",
  "                continue",
  "            try:",
  "                atoms.append({",
  "                    'index': len(atoms),",
  "                    'serial': int(line[6:11]),",
  "                    'atom': line[12:16].strip(),",
  "                    'resn': line[17:20].strip(),",
  "                    'chain': line[21:22].strip(),",
  "                    'resi': int(line[22:26]),",
  "                    'x': float(line[30:38]),",
  "                    'y': float(line[38:46]),",
  "                    'z': float(line[46:54]),",
  "                })",
  "            except ValueError:",
  "                continue",
  "    return atoms",
  "",
  "def parse_sdf(path):",
  "    with open(path, 'r', errors='replace') as fh:",
  "        lines = fh.read().splitlines()",
  "    if len(lines) < 4:",
  "        fail('SDF too short')",
  "    try:",
  "        n = int(lines[3][0:3])",
  "    except ValueError:",
  "        fail('SDF counts line not understood (need V2000)')",
  "    atoms = []",
  "    for i in range(n):",
  "        parts = lines[4 + i].split()",
  "        atoms.append({",
  "            'index': i,",
  "            'serial': i + 1,",
  "            'atom': parts[3],",
  "            'resn': 'LIG',",
  "            'chain': '',",
  "            'resi': 1,",
  "            'x': float(parts[0]),",
  "            'y': float(parts[1]),",
  "            'z': float(parts[2]),",
  "        })",
  "    return atoms",
  "",
  "def load(path):",
  "    ext = os.path.splitext(path)[1].lower()",
  "    if ext in ('.pdb', '.ent'):",
  "        return parse_pdb(path)",
  "    if ext in ('.sdf', '.mol'):",
  "        return parse_sdf(path)",
  "    fail('unsupported format: ' + ext)",
  "",
  "def select(atoms, sel):",
  "    if 'index' in sel:",
  "        for a in atoms:",
  "            if a['index'] == int(sel['index']):",
  "                return a",
  "        fail('no atom with index ' + str(sel['index']))",
  "    if 'serial' in sel:",
  "        for a in atoms:",
  "            if a['serial'] == int(sel['serial']):",
  "                return a",
  "        fail('no atom with serial ' + str(sel['serial']))",
  "    chain = str(sel.get('chain', ''))",
  "    resi = int(sel.get('resi', 0))",
  "    name = str(sel.get('atom', ''))",
  "    for a in atoms:",
  "        if a['chain'] == chain and a['resi'] == resi and a['atom'] == name:",
  "            return a",
  "    fail('no atom matching %s:%s %s' % (chain, resi, name))",
  "",
  "def vec(a, b):",
  "    return (a['x'] - b['x'], a['y'] - b['y'], a['z'] - b['z'])",
  "",
  "def dot(u, v):",
  "    return u[0] * v[0] + u[1] * v[1] + u[2] * v[2]",
  "",
  "def cross(u, v):",
  "    return (u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0])",
  "",
  "def norm(u):",
  "    return math.sqrt(dot(u, u))",
  "",
  "def dist(a, b):",
  "    return norm(vec(a, b))",
  "",
  "def angle(a, b, c):",
  "    u = vec(a, b)",
  "    v = vec(c, b)",
  "    denom = norm(u) * norm(v)",
  "    if denom == 0:",
  "        fail('degenerate angle (coincident atoms)')",
  "    cosv = max(-1.0, min(1.0, dot(u, v) / denom))",
  "    return math.degrees(math.acos(cosv))",
  "",
  "def dihedral(p0, p1, p2, p3):",
  "    b0 = tuple(-1.0 * c for c in vec(p1, p0))",
  "    b1 = vec(p2, p1)",
  "    b2 = vec(p3, p2)",
  "    n1 = norm(b1)",
  "    if n1 == 0:",
  "        fail('degenerate dihedral (coincident central atoms)')",
  "    b1 = tuple(c / n1 for c in b1)",
  "    d0 = dot(b0, b1)",
  "    d2 = dot(b2, b1)",
  "    v = tuple(b0[i] - d0 * b1[i] for i in range(3))",
  "    w = tuple(b2[i] - d2 * b1[i] for i in range(3))",
  "    if norm(v) == 0 or norm(w) == 0:",
  "        fail('degenerate dihedral (collinear atoms)')",
  "    x = dot(v, w)",
  "    y = dot(cross(b1, v), w)",
  "    return math.degrees(math.atan2(y, x))",
  "",
  "def ref(a):",
  "    return {k: a[k] for k in ('index', 'serial', 'chain', 'resi', 'resn', 'atom')}",
  "",
  "def main():",
  "    if len(sys.argv) < 6:",
  "        fail('usage: python - stdin repo_root rel_path op selectors_json')",
  "    repo, rel, op, sel_json = sys.argv[2:6]",
  "    root = os.path.realpath(repo)",
  "    path = os.path.realpath(os.path.join(root, rel))",
  "    if path != root and not path.startswith(root + os.sep):",
  "        fail('path escapes repository root')",
  "    if not os.path.isfile(path):",
  "        fail('not a file: ' + rel)",
  "    atoms = load(path)",
  "    if not atoms:",
  "        fail('no atoms parsed from ' + rel)",
  "    sels = json.loads(sel_json)",
  "    if op in ('distance', 'angle', 'dihedral'):",
  "        need = {'distance': 2, 'angle': 3, 'dihedral': 4}[op]",
  "        if not isinstance(sels, list) or len(sels) != need:",
  "            fail('op %s needs %d atom selectors' % (op, need))",
  "        picked = [select(atoms, s) for s in sels]",
  "        if op == 'distance':",
  "            value = dist(picked[0], picked[1])",
  "            unit = 'angstrom'",
  "        elif op == 'angle':",
  "            value = angle(picked[0], picked[1], picked[2])",
  "            unit = 'degree'",
  "        else:",
  "            value = dihedral(picked[0], picked[1], picked[2], picked[3])",
  "            unit = 'degree'",
  "        emit({'ok': True, 'op': op, 'value': value, 'unit': unit, 'atoms': [ref(a) for a in picked]})",
  "    if op == 'vicinity':",
  "        center = [a for a in atoms if a['chain'] == str(sels.get('chain', '')) and a['resi'] == int(sels.get('resi', 0))]",
  "        if not center:",
  "            fail('no atoms in residue %s:%s' % (sels.get('chain', ''), sels.get('resi', 0)))",
  "        radius = float(sels.get('radius', 5.0))",
  "        if radius <= 0 or radius > 50:",
  "            fail('radius out of range (0, 50]')",
  "        center_ids = set(a['index'] for a in center)",
  "        near = [a for a in atoms if a['index'] not in center_ids and min(dist(a, c) for c in center) <= radius]",
  "        residues = sorted(set('%s:%d' % (a['chain'], a['resi']) for a in near))",
  "        emit({'ok': True, 'op': op, 'atomCount': len(near), 'residues': residues[:200], 'truncated': len(residues) > 200})",
  "    fail('unknown op: ' + op)",
  "",
  "main()",
];
export const MOL_GEOMETRY_PY = MOL_GEOMETRY_LINES.join("\n");

export type MolGeometryOp = "distance" | "angle" | "dihedral" | "vicinity";

export interface MolGeometryResult {
  readonly ok: boolean;
  readonly op: string;
  readonly value: number;
  readonly unit: string;
  readonly atoms: readonly MolAtomRef[];
  readonly atomCount: number;
  readonly residues: readonly string[];
  readonly truncated: boolean;
  readonly message: string;
}

export function buildMolGeometrySpec(
  target: BridgeTarget,
  params: {
    readonly relPath: string;
    readonly op: MolGeometryOp;
    readonly selectors: unknown;
  },
): CommandSpec {
  const relPath = assertSafeRelPath(params.relPath);
  return buildTargetCommand(
    target,
    [
      target.pythonBin,
      "-",
      "stdin",
      target.repoRoot,
      relPath,
      params.op,
      JSON.stringify(params.selectors),
    ],
    {
      requirePty: false,
      stdinText: MOL_GEOMETRY_PY,
    },
  );
}

/**
 * Command channel between the server-side `magnolia_view_structure` tool and
 * the Desktop main process: one JSON command per line, appended by the tool,
 * tail-read by the GUI through the normal bridge (local / WSL / SSH).
 */
export const MOL_VIEW_COMMANDS_RELPATH =
  ".magnolia/desktop/mol-view-commands.jsonl";

const MOL_VIEW_TAIL_LINES = [
  "import json, os, sys",
  "",
  "path = os.path.join(sys.argv[2], sys.argv[3])",
  "offset = int(sys.argv[4])",
  "if not os.path.isfile(path):",
  "    print(json.dumps({'offset': 0, 'commands': []}))",
  "    sys.exit(0)",
  "size = os.path.getsize(path)",
  "if offset > size:",
  "    offset = 0",
  "with open(path, 'rb') as fh:",
  "    fh.seek(offset)",
  "    data = fh.read()",
  "cut = data.rfind(b'\\n')",
  "if cut < 0:",
  "    print(json.dumps({'offset': offset, 'commands': []}))",
  "    sys.exit(0)",
  "complete = data[:cut + 1]",
  "commands = []",
  "for line in complete.decode('utf-8', errors='replace').splitlines():",
  "    line = line.strip()",
  "    if not line:",
  "        continue",
  "    try:",
  "        commands.append(json.loads(line))",
  "    except ValueError:",
  "        continue",
  "print(json.dumps({'offset': offset + len(complete), 'commands': commands}))",
];

export const MOL_VIEW_TAIL_PY = MOL_VIEW_TAIL_LINES.join("\n");

export function buildMolViewTailSpec(
  target: BridgeTarget,
  offset: number,
): CommandSpec {
  const safeOffset = Number.isSafeInteger(offset) && offset >= 0 ? offset : 0;
  return buildTargetCommand(
    target,
    [
      target.pythonBin,
      "-",
      "stdin",
      target.repoRoot,
      MOL_VIEW_COMMANDS_RELPATH,
      String(safeOffset),
    ],
    {
      requirePty: false,
      stdinText: MOL_VIEW_TAIL_PY,
    },
  );
}

export function parseMolViewTailStdout(stdout: string): {
  readonly offset: number;
  readonly commands: readonly unknown[];
} {
  const trimmed = stdout.trim();
  if (!trimmed) return { offset: 0, commands: [] };
  const lastLine = trimmed.split(/\r?\n/).pop() || trimmed;
  const parsed = JSON.parse(lastLine) as Record<string, unknown>;
  return {
    offset:
      typeof parsed.offset === "number" && Number.isSafeInteger(parsed.offset)
        ? parsed.offset
        : 0,
    commands: Array.isArray(parsed.commands) ? parsed.commands : [],
  };
}

export function parseMolGeometryStdout(stdout: string): MolGeometryResult {
  const trimmed = stdout.trim();
  if (!trimmed) {
    throw new Error("Geometry probe returned empty stdout");
  }
  const lastLine = trimmed.split(/\r?\n/).pop() || trimmed;
  const parsed = JSON.parse(lastLine) as Record<string, unknown>;
  return {
    ok: Boolean(parsed.ok),
    op: typeof parsed.op === "string" ? parsed.op : "",
    value: typeof parsed.value === "number" ? parsed.value : 0,
    unit: typeof parsed.unit === "string" ? parsed.unit : "",
    atoms: Array.isArray(parsed.atoms)
      ? (parsed.atoms as MolAtomRef[])
      : [],
    atomCount: typeof parsed.atomCount === "number" ? parsed.atomCount : 0,
    residues: Array.isArray(parsed.residues)
      ? (parsed.residues as string[])
      : [],
    truncated: Boolean(parsed.truncated),
    message: typeof parsed.message === "string" ? parsed.message : "",
  };
}
