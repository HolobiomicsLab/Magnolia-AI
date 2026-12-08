import {
  buildTargetCommand,
  type BridgeTarget,
  type CommandSpec,
} from "./bridge.js";
import { assertIdentifier } from "./watch.js";
import {
  validateMolViewCommand,
  type MolPickMode,
  type MolViewCommand,
  type MolVicinity,
} from "./mol_view.js";

export type ArtifactCategory =
  | "structure"
  | "image"
  | "table"
  | "report"
  | "patch"
  | "log"
  | "data";

export type ArtifactEncoding = "utf8" | "base64";
export type ArtifactSource = "goal" | "run" | "lane";

export type MolStyleMode =
  | "cartoon"
  | "stick"
  | "ball_stick"
  | "sphere"
  | "line"
  | "surface";

export type MolColorScheme =
  | "chain"
  | "spectrum"
  | "element"
  | "ss"
  | "bfactor";

export interface ArtifactEntry {
  readonly id: string;
  readonly name: string;
  readonly relPath: string;
  readonly category: ArtifactCategory;
  readonly ext: string;
  readonly sizeBytes: number;
  readonly modifiedAt: string;
  readonly source: ArtifactSource;
  readonly runId: string;
}

export interface ListArtifactsResult {
  readonly ok: boolean;
  readonly checkedAt: string;
  readonly lane: string;
  readonly laneRoot: string;
  readonly message: string;
  readonly artifacts: readonly ArtifactEntry[];
}

export interface ReadArtifactResult {
  readonly ok: boolean;
  readonly lane: string;
  readonly relPath: string;
  readonly name: string;
  readonly ext: string;
  readonly category: ArtifactCategory;
  readonly mime: string;
  readonly encoding: ArtifactEncoding;
  readonly content: string;
  readonly sizeBytes: number;
  readonly truncated: boolean;
  readonly message: string;
}

export interface ParsedDelimitedTable {
  readonly headers: readonly string[];
  readonly rows: readonly (readonly string[])[];
  readonly totalRows: number;
  readonly truncated: boolean;
}

const DEFAULT_READ_MAX_BYTES = 1_500_000;
const HARD_READ_MAX_BYTES = 2_097_152;

const STRUCTURE_EXTS = new Set([
  ".pdb",
  ".ent",
  ".pdbqt",
  ".cif",
  ".mmcif",
  ".sdf",
  ".mol",
  ".mol2",
  ".xyz",
  ".pqr",
]);

/**
 * Validate a relative artifact path inside a lane directory, rejecting any
 * absolute path, drive prefix, NUL byte, backslash, or `..` traversal segment.
 */
export function assertSafeRelPath(rawPath: string): string {
  if (typeof rawPath !== "string") {
    throw new Error("Artifact relPath must be a string");
  }
  if (rawPath.includes("\0") || rawPath.includes("\r") || rawPath.includes("\n")) {
    throw new Error("Artifact relPath must not contain control characters");
  }
  const trimmed = rawPath.trim();
  if (!trimmed || trimmed.length > 512) {
    throw new Error("Artifact relPath must be 1..512 characters");
  }
  if (trimmed.startsWith("/") || trimmed.startsWith("\\") || /^[A-Za-z]:/.test(trimmed)) {
    throw new Error("Artifact relPath must be relative to the lane directory");
  }
  if (trimmed.includes("\\")) {
    throw new Error("Artifact relPath must use forward slashes");
  }
  const parts = trimmed.split("/");
  if (parts.some((seg) => !seg || seg === "." || seg === "..")) {
    throw new Error("Artifact relPath must not contain empty, '.', or '..' segments");
  }
  return parts.join("/");
}

/**
 * Clamp requested read byte budget to `[1024, HARD_READ_MAX_BYTES]`.
 */
export function clampReadMaxBytes(raw?: number): number {
  if (typeof raw !== "number" || !Number.isFinite(raw) || raw <= 0) {
    return DEFAULT_READ_MAX_BYTES;
  }
  return Math.max(1024, Math.min(HARD_READ_MAX_BYTES, Math.floor(raw)));
}

/**
 * Map a file path or extension to a 3Dmol.js parser format string.
 */
export function inferMolFormat(pathOrExt: string): string {
  const lower = pathOrExt.toLowerCase();
  const ext = lower.startsWith(".") ? lower : `.${lower.split(".").pop() || ""}`;
  switch (ext) {
    case ".cif":
    case ".mmcif":
      return "cif";
    case ".sdf":
      return "sdf";
    case ".mol2":
      return "mol2";
    case ".mol":
      return "mol";
    case ".xyz":
      return "xyz";
    case ".pqr":
      return "pqr";
    case ".pdbqt":
      return "pdbqt";
    case ".pdb":
    case ".ent":
    default:
      return "pdb";
  }
}

export function isStructureArtifact(ext: string, category?: ArtifactCategory): boolean {
  return category === "structure" || STRUCTURE_EXTS.has(ext.toLowerCase());
}

const ARTIFACT_LIST_LINES = [
  "import json, os, pathlib, sys",
  "from datetime import datetime, timezone",
  "",
  "repo_root = pathlib.Path(sys.argv[2])",
  "lane = sys.argv[3]",
  "goal_id = sys.argv[4] if len(sys.argv) > 4 else ''",
  "work_item_id = sys.argv[5] if len(sys.argv) > 5 else ''",
  "code_dir = repo_root / 'opencode_cc_mem'",
  "checked_at = datetime.now(timezone.utc).isoformat()",
  "",
  "if str(code_dir) not in sys.path:",
  "    sys.path.insert(0, str(code_dir))",
  "",
  "def _fail(msg):",
  "    print(json.dumps({",
  "        'ok': False,",
  "        'checkedAt': checked_at,",
  "        'lane': lane,",
  "        'laneRoot': '',",
  "        'message': msg,",
  "        'artifacts': [],",
  "    }))",
  "    raise SystemExit(0)",
  "",
  "try:",
  "    from router_runner import front",
  "except Exception as exc:",
  "    _fail(f'front module unavailable: {exc}')",
  "",
  "try:",
  "    proj_dir = front.lane_project(None, lane)",
  "except Exception as exc:",
  "    _fail(f'unknown lane {lane}: {exc}')",
  "",
  "base_real = proj_dir.resolve()",
  "if not base_real.is_dir():",
  "    _fail(f'lane directory not found: {base_real}')",
  "",
  "STRUCT_EXTS = {'.pdb', '.ent', '.pdbqt', '.cif', '.mmcif', '.sdf', '.mol', '.mol2', '.xyz', '.pqr'}",
  "IMAGE_EXTS = {'.png', '.jpg', '.jpeg', '.webp', '.gif', '.svg'}",
  "TABLE_EXTS = {'.csv', '.tsv'}",
  "REPORT_EXTS = {'.md', '.markdown', '.rst'}",
  "PATCH_EXTS = {'.patch', '.diff'}",
  "LOG_EXTS = {'.log', '.out', '.err'}",
  "DATA_EXTS = {'.json', '.jsonl', '.yaml', '.yml', '.txt', '.py', '.toml'}",
  "ALL_EXTS = STRUCT_EXTS | IMAGE_EXTS | TABLE_EXTS | REPORT_EXTS | PATCH_EXTS | LOG_EXTS | DATA_EXTS",
  "SKIP_DIRS = {'.git', 'node_modules', '.venv', '__pycache__', '.pytest_cache', 'chroma_db', 'backups'}",
  "",
  "def _classify(p):",
  "    ext = p.suffix.lower()",
  "    if ext in STRUCT_EXTS: return 'structure', ext",
  "    if ext in IMAGE_EXTS: return 'image', ext",
  "    if ext in TABLE_EXTS: return 'table', ext",
  "    if ext in REPORT_EXTS: return 'report', ext",
  "    if ext in PATCH_EXTS: return 'patch', ext",
  "    if ext in LOG_EXTS: return 'log', ext",
  "    return 'data', ext",
  "",
  "def _inside_base(cand):",
  "    try:",
  "        rp = cand.resolve()",
  "        return rp == base_real or base_real in rp.parents",
  "    except OSError:",
  "        return False",
  "",
  "seen = {}",
  "visited_files = 0",
  "MAX_VISITED = 4000",
  "",
  "def _add_file(fp, source, run_id='', priority=0):",
  "    global visited_files",
  "    if visited_files >= MAX_VISITED:",
  "        return",
  "    if not fp.is_file() or not _inside_base(fp):",
  "        return",
  "    ext = fp.suffix.lower()",
  "    if ext not in ALL_EXTS:",
  "        return",
  "    try:",
  "        rel = fp.resolve().relative_to(base_real).as_posix()",
  "        st = fp.stat()",
  "    except Exception:",
  "        return",
  "    visited_files += 1",
  "    cat, _ = _classify(fp)",
  "    mtime = st.st_mtime",
  "    mod_iso = datetime.fromtimestamp(mtime, timezone.utc).isoformat()",
  "    rank = (priority, 1 if cat == 'structure' else 0, mtime)",
  "    prev = seen.get(rel)",
  "    if prev is not None and prev[0] >= rank:",
  "        return",
  "    seen[rel] = (rank, {",
  "        'id': rel,",
  "        'name': fp.name,",
  "        'relPath': rel,",
  "        'category': cat,",
  "        'ext': ext,",
  "        'sizeBytes': int(st.st_size),",
  "        'modifiedAt': mod_iso,",
  "        'source': source,",
  "        'runId': run_id,",
  "    })",
  "",
  "def _scan_tree(root_dir, source, run_id='', max_depth=4, priority=0):",
  "    if not root_dir.is_dir() or not _inside_base(root_dir):",
  "        return",
  "    stack = [(root_dir, 0)]",
  "    while stack and visited_files < MAX_VISITED:",
  "        cur, depth = stack.pop()",
  "        try:",
  "            entries = sorted(cur.iterdir(), key=lambda p: p.name)",
  "        except OSError:",
  "            continue",
  "        for child in entries:",
  "            if child.name in SKIP_DIRS:",
  "                continue",
  "            if child.is_dir():",
  "                if depth < max_depth and _inside_base(child):",
  "                    stack.append((child, depth + 1))",
  "            else:",
  "                _add_file(child, source, run_id, priority)",
  "",
  "# 1. Scan active goal directory and linked run directories when goal_id is provided",
  "linked_wis = set()",
  "if goal_id:",
  "    gdir = base_real / '.magnolia' / 'goals' / goal_id",
  "    if gdir.is_dir():",
  "        _scan_tree(gdir, 'goal', goal_id, max_depth=4, priority=3)",
  "        b_map = gdir / 'backend' / 'work-items.json'",
  "        if b_map.is_file():",
  "            try:",
  "                raw = json.loads(b_map.read_text(encoding='utf-8'))",
  "                if isinstance(raw, dict):",
  "                    for v in raw.values():",
  "                        if isinstance(v, dict) and isinstance(v.get('work_item'), str) and v['work_item']:",
  "                            linked_wis.add(v['work_item'])",
  "            except Exception:",
  "                pass",
  "        rroot = gdir / 'rounds'",
  "        if rroot.is_dir():",
  "            for rdir in rroot.iterdir():",
  "                if not rdir.is_dir(): continue",
  "                for step in ('make', 'apply', 'rollback'):",
  "                    ap = rdir / f'{step}-approval.json'",
  "                    if ap.is_file():",
  "                        try:",
  "                            d = json.loads(ap.read_text(encoding='utf-8'))",
  "                            if isinstance(d, dict) and isinstance(d.get('work_item'), str) and d['work_item']:",
  "                                linked_wis.add(d['work_item'])",
  "                        except Exception:",
  "                            pass",
  "",
  "# 2. Scan recent run directories under runs/",
  "runs_dir = base_real / 'runs'",
  "if runs_dir.is_dir():",
  "    run_dirs = []",
  "    try:",
  "        for c in runs_dir.iterdir():",
  "            if c.is_dir() and c.name not in SKIP_DIRS and _inside_base(c):",
  "                try:",
  "                    mt = c.stat().st_mtime",
  "                except OSError:",
  "                    mt = 0.0",
  "                match_wi = 1 if ((work_item_id and work_item_id in c.name) or any(wi in c.name for wi in linked_wis)) else 0",
  "                run_dirs.append((match_wi, mt, c))",
  "    except OSError:",
  "        pass",
  "    run_dirs.sort(key=lambda t: (t[0], t[1]), reverse=True)",
  "    for match_wi, _mt, c in run_dirs[:25]:",
  "        _scan_tree(c, 'run', c.name, max_depth=4, priority=(4 if match_wi else 1))",
  "",
  "# 3. Scan curated lane artifact directories and top-level files",
  "for sub in ('structures', 'structures_for_review', 'reference_structures', 'reports', 'docs', 'output', 'src', 'tests'):",
  "    _scan_tree(base_real / sub, 'lane', '', max_depth=3, priority=2)",
  "try:",
  "    for top in base_real.iterdir():",
  "        if top.is_file():",
  "            _add_file(top, 'lane', '', priority=1)",
  "except OSError:",
  "    pass",
  "",
  "items = [v[1] for v in sorted(seen.values(), key=lambda x: x[0], reverse=True)][:150]",
  "print(json.dumps({",
  "    'ok': True,",
  "    'checkedAt': checked_at,",
  "    'lane': lane,",
  "    'laneRoot': str(base_real),",
  "    'message': f'{len(items)} artifact(s) in {lane}',",
  "    'artifacts': items,",
  "}))",
];

export const ARTIFACT_LIST_PY = ARTIFACT_LIST_LINES.join("\n");

const ARTIFACT_READ_LINES = [
  "import base64, json, mimetypes, pathlib, sys",
  "",
  "repo_root = pathlib.Path(sys.argv[2])",
  "lane = sys.argv[3]",
  "rel_path = sys.argv[4]",
  "max_bytes = int(sys.argv[5]) if len(sys.argv) > 5 else 1500000",
  "max_bytes = max(1024, min(2097152, max_bytes))",
  "code_dir = repo_root / 'opencode_cc_mem'",
  "",
  "if str(code_dir) not in sys.path:",
  "    sys.path.insert(0, str(code_dir))",
  "",
  "STRUCT_EXTS = {'.pdb', '.ent', '.pdbqt', '.cif', '.mmcif', '.sdf', '.mol', '.mol2', '.xyz', '.pqr'}",
  "IMAGE_EXTS = {'.png', '.jpg', '.jpeg', '.webp', '.gif', '.svg'}",
  "TABLE_EXTS = {'.csv', '.tsv'}",
  "REPORT_EXTS = {'.md', '.markdown', '.rst'}",
  "PATCH_EXTS = {'.patch', '.diff'}",
  "LOG_EXTS = {'.log', '.out', '.err'}",
  "DATA_EXTS = {'.json', '.jsonl', '.yaml', '.yml', '.txt', '.py', '.toml'}",
  "ALL_EXTS = STRUCT_EXTS | IMAGE_EXTS | TABLE_EXTS | REPORT_EXTS | PATCH_EXTS | LOG_EXTS | DATA_EXTS",
  "BINARY_IMAGES = {'.png', '.jpg', '.jpeg', '.webp', '.gif'}",
  "",
  "def _cat_for(ext):",
  "    if ext in STRUCT_EXTS: return 'structure'",
  "    if ext in IMAGE_EXTS: return 'image'",
  "    if ext in TABLE_EXTS: return 'table'",
  "    if ext in REPORT_EXTS: return 'report'",
  "    if ext in PATCH_EXTS: return 'patch'",
  "    if ext in LOG_EXTS: return 'log'",
  "    return 'data'",
  "",
  "def _fail(msg, ext=''):",
  "    print(json.dumps({",
  "        'ok': False,",
  "        'lane': lane,",
  "        'relPath': rel_path,",
  "        'name': pathlib.PurePosixPath(rel_path).name if rel_path else '',",
  "        'ext': ext,",
  "        'category': _cat_for(ext),",
  "        'mime': 'text/plain',",
  "        'encoding': 'utf8',",
  "        'content': '',",
  "        'sizeBytes': 0,",
  "        'truncated': False,",
  "        'message': msg,",
  "    }))",
  "    raise SystemExit(0)",
  "",
  "if not rel_path or '\\x00' in rel_path or '\\\\' in rel_path or rel_path.startswith('/'):",
  "    _fail('invalid relative artifact path')",
  "parts = rel_path.split('/')",
  "if any(not p or p in ('.', '..') for p in parts):",
  "    _fail('path traversal rejected')",
  "",
  "try:",
  "    from router_runner import front",
  "    proj_dir = front.lane_project(None, lane)",
  "except Exception as exc:",
  "    _fail(f'failed to resolve lane {lane}: {exc}')",
  "",
  "base_real = proj_dir.resolve()",
  "try:",
  "    target_real = (base_real / pathlib.PurePosixPath(*parts)).resolve()",
  "except OSError as exc:",
  "    _fail(f'invalid target path: {exc}')",
  "",
  "if target_real != base_real and base_real not in target_real.parents:",
  "    _fail('artifact path escapes lane directory')",
  "if not target_real.is_file():",
  "    _fail('artifact file not found')",
  "",
  "ext = target_real.suffix.lower()",
  "if target_real.name.startswith('.env') or ext not in ALL_EXTS:",
  "    _fail(f'unsupported or restricted artifact file type: {target_real.name}', ext)",
  "cat = _cat_for(ext)",
  "try:",
  "    size_bytes = int(target_real.stat().st_size)",
  "except OSError as exc:",
  "    _fail(f'stat failed: {exc}', ext)",
  "",
  "mime = 'image/svg+xml' if ext == '.svg' else (mimetypes.guess_type(target_real.name)[0] or 'text/plain')",
  "",
  "if ext in BINARY_IMAGES or ext == '.svg':",
  "    if size_bytes > max_bytes:",
  "        _fail(f'image exceeds {max_bytes} byte preview cap ({size_bytes} bytes)', ext)",
  "    try:",
  "        raw = target_real.read_bytes()",
  "    except OSError as exc:",
  "        _fail(f'read failed: {exc}', ext)",
  "    print(json.dumps({",
  "        'ok': True,",
  "        'lane': lane,",
  "        'relPath': rel_path,",
  "        'name': target_real.name,",
  "        'ext': ext,",
  "        'category': cat,",
  "        'mime': mime,",
  "        'encoding': 'base64',",
  "        'content': base64.b64encode(raw).decode('ascii'),",
  "        'sizeBytes': size_bytes,",
  "        'truncated': False,",
  "        'message': f'{target_real.name} ({size_bytes} bytes)',",
  "    }))",
  "    raise SystemExit(0)",
  "",
  "truncated = size_bytes > max_bytes",
  "try:",
  "    with open(target_real, 'rb') as fh:",
  "        raw = fh.read(max_bytes)",
  "except OSError as exc:",
  "    _fail(f'read failed: {exc}', ext)",
  "",
  "if b'\\x00' in raw:",
  "    _fail(f'binary file ({size_bytes} bytes) is not previewable as text', ext)",
  "",
  "text = raw.decode('utf-8', errors='replace')",
  "if truncated:",
  "    nl = text.rfind('\\n')",
  "    if nl > 0:",
  "        text = text[:nl]",
  "",
  "print(json.dumps({",
  "    'ok': True,",
  "    'lane': lane,",
  "    'relPath': rel_path,",
  "    'name': target_real.name,",
  "    'ext': ext,",
  "    'category': cat,",
  "    'mime': mime,",
  "    'encoding': 'utf8',",
  "    'content': text,",
  "    'sizeBytes': size_bytes,",
  "    'truncated': truncated,",
  "    'message': f'{target_real.name} ({size_bytes} bytes' + (', truncated)' if truncated else ')'),",
  "}))",
];

export const ARTIFACT_READ_PY = ARTIFACT_READ_LINES.join("\n");

export function buildListArtifactsSpec(
  target: BridgeTarget,
  params: {
    readonly lane: string;
    readonly goalId?: string;
    readonly workItemId?: string;
  },
): CommandSpec {
  const lane = assertIdentifier(params.lane, "lane");
  const goalId = params.goalId ? assertIdentifier(params.goalId, "goalId") : "";
  const workItemId = params.workItemId
    ? assertIdentifier(params.workItemId, "workItemId")
    : "";
  return buildTargetCommand(
    target,
    [
      target.pythonBin,
      "-",
      "stdin",
      target.repoRoot,
      lane,
      goalId,
      workItemId,
    ],
    {
      requirePty: false,
      stdinText: ARTIFACT_LIST_PY,
    },
  );
}

export function buildReadArtifactSpec(
  target: BridgeTarget,
  params: {
    readonly lane: string;
    readonly relPath: string;
    readonly maxBytes?: number;
  },
): CommandSpec {
  const lane = assertIdentifier(params.lane, "lane");
  const relPath = assertSafeRelPath(params.relPath);
  const maxBytes = clampReadMaxBytes(params.maxBytes);
  return buildTargetCommand(
    target,
    [
      target.pythonBin,
      "-",
      "stdin",
      target.repoRoot,
      lane,
      relPath,
      String(maxBytes),
    ],
    {
      requirePty: false,
      stdinText: ARTIFACT_READ_PY,
    },
  );
}

export function parseListArtifactsStdout(stdout: string): ListArtifactsResult {
  const trimmed = stdout.trim();
  if (!trimmed) {
    throw new Error("Artifact list probe returned empty stdout");
  }
  const lastLine = trimmed.split(/\r?\n/).pop() || trimmed;
  const parsed = JSON.parse(lastLine) as Record<string, unknown>;
  return {
    ok: Boolean(parsed.ok),
    checkedAt:
      typeof parsed.checkedAt === "string" && parsed.checkedAt
        ? parsed.checkedAt
        : new Date().toISOString(),
    lane: typeof parsed.lane === "string" ? parsed.lane : "",
    laneRoot: typeof parsed.laneRoot === "string" ? parsed.laneRoot : "",
    message: typeof parsed.message === "string" ? parsed.message : "",
    artifacts: Array.isArray(parsed.artifacts)
      ? (parsed.artifacts as ArtifactEntry[])
      : [],
  };
}

export function parseReadArtifactStdout(stdout: string): ReadArtifactResult {
  const trimmed = stdout.trim();
  if (!trimmed) {
    throw new Error("Artifact read probe returned empty stdout");
  }
  const lastLine = trimmed.split(/\r?\n/).pop() || trimmed;
  const parsed = JSON.parse(lastLine) as Record<string, unknown>;
  const category =
    typeof parsed.category === "string"
      ? (parsed.category as ArtifactCategory)
      : "data";
  const encoding = parsed.encoding === "base64" ? "base64" : "utf8";
  return {
    ok: Boolean(parsed.ok),
    lane: typeof parsed.lane === "string" ? parsed.lane : "",
    relPath: typeof parsed.relPath === "string" ? parsed.relPath : "",
    name: typeof parsed.name === "string" ? parsed.name : "",
    ext: typeof parsed.ext === "string" ? parsed.ext : "",
    category,
    mime: typeof parsed.mime === "string" ? parsed.mime : "text/plain",
    encoding,
    content: typeof parsed.content === "string" ? parsed.content : "",
    sizeBytes: typeof parsed.sizeBytes === "number" ? parsed.sizeBytes : 0,
    truncated: Boolean(parsed.truncated),
    message: typeof parsed.message === "string" ? parsed.message : "",
  };
}

/**
 * Safely serialize any JS value for inline `<script>` embedding so substrings like
 * `</script>` inside scientific files or labels cannot break out of script context.
 */
export function escapeInlineScriptJson(value: unknown): string {
  return JSON.stringify(value)
    .replace(/</g, "\\u003c")
    .replace(/>/g, "\\u003e")
    .replace(/&/g, "\\u0026")
    .replace(/\u2028/g, "\\u2028")
    .replace(/\u2029/g, "\\u2029");
}

/**
 * Build a strictly sandboxed, zero-CDN HTML document (`srcdoc`) for `<iframe sandbox="allow-scripts">`
 * (NO `allow-same-origin`). Content-Security-Policy forbids all network connections and external scripts.
 */
export function buildSandboxedMolHtml(params: {
  readonly script3dmol: string;
  readonly structureText: string;
  readonly format: string;
  readonly label: string;
  readonly styleMode: MolStyleMode;
  readonly colorScheme: MolColorScheme;
  readonly background?: string;
  readonly pickMode?: MolPickMode;
  readonly vicinity?: MolVicinity | null;
  /** Replayable overlay commands (D6 follow-up): drawn after the initial view. */
  readonly initialCommands?: readonly MolViewCommand[];
}): string {
  const safeScript = params.script3dmol.replace(/<\/script/gi, "<\\/script");
  const initialCommands = (params.initialCommands ?? [])
    .map((command) => validateMolViewCommand(command))
    .filter((command): command is MolViewCommand => command !== null)
    .slice(-32);
  const pickMode: MolPickMode =
    params.pickMode === "distance" ||
    params.pickMode === "angle" ||
    params.pickMode === "dihedral"
      ? params.pickMode
      : "select";
  const vicinity =
    params.vicinity &&
    Number.isSafeInteger(params.vicinity.resi) &&
    typeof params.vicinity.chain === "string" &&
    params.vicinity.chain.length <= 4 &&
    typeof params.vicinity.radius === "number" &&
    Number.isFinite(params.vicinity.radius) &&
    params.vicinity.radius > 0 &&
    params.vicinity.radius <= 50
      ? {
          resi: params.vicinity.resi,
          chain: params.vicinity.chain,
          radius: params.vicinity.radius,
        }
      : null;
  const configJson = escapeInlineScriptJson({
    data: params.structureText,
    format: params.format,
    label: params.label,
    styleMode: params.styleMode,
    colorScheme: params.colorScheme,
    background: params.background || "#11161f",
    pickMode,
    vicinity,
    initialCommands,
  });

  return [
    "<!DOCTYPE html>",
    "<html lang=\"en\">",
    "<head>",
    "<meta charset=\"utf-8\">",
    "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; connect-src 'none';\">",
    "<style>",
    "html,body{margin:0;padding:0;width:100%;height:100%;overflow:hidden;background:" +
      (params.background === "#ffffff" ? "#ffffff" : "#11161f") +
      ";font-family:system-ui,-apple-system,sans-serif;color:#e2e8f0;}",
    "#viewport{position:relative;width:100%;height:100%;}",
    "#hud{position:absolute;top:6px;left:8px;right:8px;display:flex;justify-content:space-between;align-items:center;pointer-events:none;z-index:10;font-size:11px;}",
    "#hud .pill{pointer-events:auto;background:rgba(15,23,42,0.72);color:#e2e8f0;padding:2px 7px;border-radius:4px;border:1px solid rgba(148,163,184,0.3);}",
    "#hud button{pointer-events:auto;background:rgba(15,23,42,0.78);color:#f8fafc;border:1px solid rgba(148,163,184,0.4);border-radius:4px;padding:2px 8px;font-size:11px;cursor:pointer;}",
    "#err{position:absolute;inset:0;display:none;align-items:center;justify-content:center;padding:16px;text-align:center;color:#fca5a5;font-size:12px;}",
    "#toolbar{position:absolute;left:8px;right:8px;bottom:6px;display:flex;flex-wrap:wrap;gap:4px;align-items:center;z-index:10;font-size:11px;}",
    "#toolbar button{background:rgba(15,23,42,0.78);color:#f8fafc;border:1px solid rgba(148,163,184,0.4);border-radius:4px;padding:2px 7px;font-size:11px;cursor:pointer;}",
    "#toolbar button.active{background:#2563eb;border-color:#60a5fa;}",
    "#toolbar input{width:44px;background:rgba(15,23,42,0.78);color:#f8fafc;border:1px solid rgba(148,163,184,0.4);border-radius:4px;padding:2px 4px;font-size:11px;}",
    "#toolbar input#vic-chain{width:26px;}",
    "#toolbar input#vic-radius{width:38px;}",
    "#toolbar .lbl{color:#94a3b8;}",
    "#status{position:absolute;left:8px;bottom:34px;z-index:10;font-size:11px;color:#fbbf24;pointer-events:none;}",
    "</style>",
    "</head>",
    "<body>",
    "<div id=\"viewport\">",
    "  <div id=\"hud\">",
    "    <span class=\"pill\" id=\"hud-label\"></span>",
    "    <button type=\"button\" id=\"reset-btn\">Reset View</button>",
    "  </div>",
    "  <div id=\"status\"></div>",
    "  <div id=\"toolbar\">",
    "    <button type=\"button\" id=\"mode-select\">Select</button>",
    "    <button type=\"button\" id=\"mode-distance\">Distance</button>",
    "    <button type=\"button\" id=\"mode-angle\">Angle</button>",
    "    <button type=\"button\" id=\"mode-dihedral\">Dihedral</button>",
    "    <span class=\"lbl\">vicinity:</span>",
    "    <input id=\"vic-resi\" type=\"number\" step=\"1\" value=\"1\" title=\"residue number\">",
    "    <input id=\"vic-chain\" type=\"text\" maxlength=\"2\" value=\"\" title=\"chain (blank = any)\">",
    "    <input id=\"vic-radius\" type=\"number\" step=\"0.5\" min=\"0.5\" max=\"50\" value=\"5\" title=\"radius (Angstrom)\">",
    "    <button type=\"button\" id=\"vic-apply\">Apply</button>",
    "    <button type=\"button\" id=\"clear-btn\">Clear</button>",
    "  </div>",
    "  <div id=\"err\"></div>",
    "</div>",
    "<script>",
    safeScript,
    "</script>",
    "<script>",
    "(function(){",
    "  var cfg = " + configJson + ";",
    "  var labelEl = document.getElementById('hud-label');",
    "  var errEl = document.getElementById('err');",
    "  var vp = document.getElementById('viewport');",
    "  var resetBtn = document.getElementById('reset-btn');",
    "  var statusEl = document.getElementById('status');",
    "  var replaying = false;",
    "  if (labelEl) labelEl.textContent = cfg.label + ' (' + cfg.format.toUpperCase() + ')';",
    "  function fail(msg){ if (errEl) { errEl.style.display='flex'; errEl.textContent=msg; } }",
    "  function post(msg){ if (replaying) return; msg.source = 'magnolia.mol'; if (window.parent && window.parent !== window) window.parent.postMessage(msg, '*'); }",
    "  if (!window.$3Dmol || typeof window.$3Dmol.createViewer !== 'function') {",
    "    fail('3Dmol viewer failed to initialize inside sandbox');",
    "    return;",
    "  }",
    "  try {",
    "    var viewer = window.$3Dmol.createViewer(vp, { backgroundColor: cfg.background });",
    "    var model = viewer.addModel(cfg.data, cfg.format);",
    "    var atoms = model ? model.selectedAtoms({}) : [];",
    "    if (!atoms || !atoms.length) {",
    "      fail('No atoms parsed from structure (' + cfg.format + ')');",
    "      return;",
    "    }",
    "    var colorSpec = {};",
    "    if (cfg.colorScheme === 'chain') colorSpec = { colorscheme: 'chain' };",
    "    else if (cfg.colorScheme === 'spectrum') colorSpec = { color: 'spectrum' };",
    "    else if (cfg.colorScheme === 'ss') colorSpec = { colorscheme: 'ssJmol' };",
    "    else if (cfg.colorScheme === 'bfactor') colorSpec = { colorscheme: { prop: 'b', gradient: 'roygb', min: 0, max: 100 } };",
    "    else colorSpec = { colorscheme: 'default' };",
    "    var sm = cfg.styleMode;",
    "    var isSmallFmt = (cfg.format === 'sdf' || cfg.format === 'mol' || cfg.format === 'mol2' || cfg.format === 'xyz');",
    "    var hasPolymer = !isSmallFmt && atoms.some(function(a){ return !a.hetflag && (a.atom === 'CA' || a.atom === 'P'); });",
    "    function applyBaseStyle(){",
    "      viewer.setStyle({}, {});",
    "      if (sm === 'stick') viewer.setStyle({}, { stick: Object.assign({ radius: 0.18 }, colorSpec) });",
    "      else if (sm === 'ball_stick') viewer.setStyle({}, { stick: Object.assign({ radius: 0.14 }, colorSpec), sphere: Object.assign({ scale: 0.25 }, colorSpec) });",
    "      else if (sm === 'sphere') viewer.setStyle({}, { sphere: colorSpec });",
    "      else if (sm === 'line') viewer.setStyle({}, { line: colorSpec });",
    "      else if (sm === 'surface') {",
    "        if (hasPolymer) { viewer.setStyle({ hetflag: false }, { cartoon: Object.assign({}, colorSpec) }); viewer.setStyle({ hetflag: true }, { stick: Object.assign({ radius: 0.16 }, colorSpec) }); }",
    "        else { viewer.setStyle({}, { stick: Object.assign({ radius: 0.16 }, colorSpec) }); }",
    "      } else if (hasPolymer) {",
    "        viewer.setStyle({ hetflag: false }, { cartoon: Object.assign({}, colorSpec) });",
    "        viewer.setStyle({ hetflag: true }, { stick: Object.assign({ radius: 0.18 }, colorSpec) });",
    "      } else {",
    "        viewer.setStyle({}, { stick: Object.assign({ radius: 0.14 }, colorSpec), sphere: Object.assign({ scale: 0.25 }, colorSpec) });",
    "      }",
    "    }",
    "    if (sm === 'surface') viewer.addSurface(window.$3Dmol.SurfaceType.VDW, { opacity: 0.72, color: 'white' });",
    "    applyBaseStyle();",
    "    var pickMode = cfg.pickMode || 'select';",
    "    var picked = [];",
    "    var modeBtns = { select: document.getElementById('mode-select'), distance: document.getElementById('mode-distance'), angle: document.getElementById('mode-angle'), dihedral: document.getElementById('mode-dihedral') };",
    "    function needed(){ return pickMode === 'distance' ? 2 : pickMode === 'angle' ? 3 : pickMode === 'dihedral' ? 4 : 0; }",
    "    function refName(r){ var where = r.resi ? ((r.chain || '-') + ':' + r.resi) : ('atom #' + r.serial); return where + ' ' + r.atom; }",
    "    function atomRef(a){ return { index: a.index, serial: (typeof a.serial === 'number' ? a.serial : a.index + 1), chain: (typeof a.chain === 'string' ? a.chain : ''), resi: (Number.isSafeInteger(a.resi) ? a.resi : 0), resn: (typeof a.resn === 'string' && a.resn ? a.resn : (a.elem || '')), atom: (typeof a.atom === 'string' && a.atom ? a.atom : (a.elem || '?')) }; }",
    "    function setStatus(){",
    "      var txt = pickMode === 'select' ? 'click an atom to select it' : pickMode + ': pick ' + needed() + ' atoms (' + picked.length + '/' + needed() + ')';",
    "      if (statusEl) statusEl.textContent = txt;",
    "      Object.keys(modeBtns).forEach(function(k){ var b = modeBtns[k]; if (b) { if (k === pickMode) b.classList.add('active'); else b.classList.remove('active'); } });",
    "    }",
    "    function setMode(m){ pickMode = m; picked = []; setStatus(); }",
    "    Object.keys(modeBtns).forEach(function(k){ var b = modeBtns[k]; if (b) b.addEventListener('click', function(){ setMode(k); }); });",
    "    function center(a){ return { x: a.x, y: a.y, z: a.z }; }",
    "    function marker(a){ viewer.addSphere({ center: center(a), radius: 0.3, color: '#fbbf24' }); }",
    "    function dist(a, b){ var dx=a.x-b.x, dy=a.y-b.y, dz=a.z-b.z; return Math.sqrt(dx*dx+dy*dy+dz*dz); }",
    "    function vsub(a, b){ return { x: a.x-b.x, y: a.y-b.y, z: a.z-b.z }; }",
    "    function vdot(u, v){ return u.x*v.x + u.y*v.y + u.z*v.z; }",
    "    function vnorm(u){ return Math.sqrt(vdot(u, u)); }",
    "    function angleVal(a, b, c){",
    "      var u = vsub(a, b), v = vsub(c, b);",
    "      var denom = vnorm(u) * vnorm(v);",
    "      if (denom === 0) return NaN;",
    "      var cosv = vdot(u, v) / denom;",
    "      cosv = Math.max(-1, Math.min(1, cosv));",
    "      return Math.acos(cosv) * 180 / Math.PI;",
    "    }",
    "    function dihedralVal(p0, p1, p2, p3){",
    "      var d = vsub(p1, p0); var b0 = { x: -d.x, y: -d.y, z: -d.z };",
    "      var b1 = vsub(p2, p1), b2 = vsub(p3, p2);",
    "      var n1 = vnorm(b1); if (n1 === 0) return NaN;",
    "      b1 = { x: b1.x/n1, y: b1.y/n1, z: b1.z/n1 };",
    "      var d0 = vdot(b0, b1), d2 = vdot(b2, b1);",
    "      var v = { x: b0.x-d0*b1.x, y: b0.y-d0*b1.y, z: b0.z-d0*b1.z };",
    "      var w = { x: b2.x-d2*b1.x, y: b2.y-d2*b1.y, z: b2.z-d2*b1.z };",
    "      if (vnorm(v) === 0 || vnorm(w) === 0) return NaN;",
    "      var cr = { x: b1.y*v.z-b1.z*v.y, y: b1.z*v.x-b1.x*v.z, z: b1.x*v.y-b1.y*v.x };",
    "      return Math.atan2(vdot(cr, w), vdot(v, w)) * 180 / Math.PI;",
    "    }",
    "    function drawMeasurement(mode, refs, coords, value){",
    "      var i; for (i = 0; i < coords.length; i += 1) marker(coords[i]);",
    "      for (i = 0; i + 1 < coords.length; i += 1) {",
    "        viewer.addCylinder({ start: center(coords[i]), end: center(coords[i+1]), radius: 0.06, color: '#fbbf24', dashed: true });",
    "      }",
    "      var unit = mode === 'distance' ? ' A' : ' deg';",
    "      viewer.addLabel(value.toFixed(2) + unit, { position: center(coords[0]), fontSize: 12, fontColor: '#fbbf24', backgroundColor: '#11161f', backgroundOpacity: 0.7 });",
    "      viewer.render();",
    "    }",
    "    function measureValue(mode, c){",
    "      if (mode === 'distance') return dist(c[0], c[1]);",
    "      if (mode === 'angle') return angleVal(c[0], c[1], c[2]);",
    "      return dihedralVal(c[0], c[1], c[2], c[3]);",
    "    }",
    "    var selectAtoms = {};",
    "    var selectLabels = {};",
    "    function applySelectStyle(a){",
    "      var sel = (Number.isSafeInteger(a.resi) ? { resi: a.resi } : { index: a.index }); if (a.chain) sel.chain = a.chain;",
    "      viewer.addStyle(sel, { stick: { radius: 0.22, color: '#fbbf24' } });",
    "    }",
    "    function drawSelect(a){",
    "      selectAtoms[a.index] = a;",
    "      if (selectLabels[a.index]) { viewer.removeLabel(selectLabels[a.index]); delete selectLabels[a.index]; }",
    "      applySelectStyle(a);",
    "      selectLabels[a.index] = viewer.addLabel(refName(atomRef(a)), { position: center(a), fontSize: 12, fontColor: '#fbbf24', backgroundColor: '#11161f', backgroundOpacity: 0.7 });",
    "      viewer.render();",
    "    }",
    "    function deselectAtom(a){",
    "      if (!a || typeof a.index !== 'number') return;",
    "      if (selectLabels[a.index]) { viewer.removeLabel(selectLabels[a.index]); delete selectLabels[a.index]; }",
    "      delete selectAtoms[a.index];",
    "      applyBaseStyle();",
    "      Object.keys(selectAtoms).forEach(function(k){ applySelectStyle(selectAtoms[k]); });",
    "      viewer.render();",
    "    }",
    "    function onAtomClick(a){",
    "      if (!a || typeof a.index !== 'number') return;",
    "      if (pickMode === 'select') {",
    "        drawSelect(a);",
    "        post({ type: 'pick', atom: atomRef(a) });",
    "        return;",
    "      }",
    "      picked.push(a); marker(a); viewer.render(); setStatus();",
    "      if (picked.length === needed()) {",
    "        var refs = picked.map(atomRef);",
    "        var value = measureValue(pickMode, picked);",
    "        if (!isFinite(value)) {",
    "          picked = [];",
    "          if (statusEl) statusEl.textContent = 'degenerate geometry (coincident or collinear atoms); pick again';",
    "          return;",
    "        }",
    "        drawMeasurement(pickMode, refs, picked, value);",
    "        post({ type: 'measurement', mode: pickMode, atoms: refs, value: value, unit: (pickMode === 'distance' ? 'angstrom' : 'degree') });",
    "        picked = []; setStatus();",
    "      }",
    "    }",
    "    viewer.setClickable({}, true, function(a){ onAtomClick(a); });",
    "    function restoreView(){ viewer.removeAllShapes(); viewer.removeAllLabels(); selectAtoms = {}; selectLabels = {}; applyBaseStyle(); viewer.render(); }",
    "    function applyVicinity(v){",
    "      restoreView();",
    "      var centerSel = { resi: v.resi }; if (v.chain) centerSel.chain = v.chain;",
    "      var centerAtoms = model.selectedAtoms(centerSel);",
    "      if (!centerAtoms.length) {",
    "        // No such residue in this structure (SDF has no residues, or an",
    "        // overlay replayed from another file): zooming to an empty",
    "        // selection blanks the camera, so keep the whole view.",
    "        viewer.zoomTo(); viewer.render(); return;",
    "      }",
    "      var nearSel = { within: { distance: v.radius, sel: centerSel } };",
    "      viewer.addStyle(nearSel, { stick: { radius: 0.22 } });",
    "      var nearAtoms = model.selectedAtoms(nearSel);",
    "      viewer.addLabel((v.chain || '-') + ':' + v.resi + ' +' + v.radius + 'A', { position: center(centerAtoms[0]), fontSize: 12, fontColor: '#7dd3fc', backgroundColor: '#11161f', backgroundOpacity: 0.7 });",
    "      viewer.zoomTo(nearSel); viewer.render();",
    "      post({ type: 'vicinity', vicinity: v, atomCount: Math.max(0, nearAtoms.length - centerAtoms.length) });",
    "    }",
    "    var vicApply = document.getElementById('vic-apply');",
    "    if (vicApply) vicApply.addEventListener('click', function(){",
    "      var resi = parseInt(document.getElementById('vic-resi').value, 10);",
    "      var chain = document.getElementById('vic-chain').value.trim();",
    "      var radius = parseFloat(document.getElementById('vic-radius').value);",
    "      if (!Number.isSafeInteger(resi) || !(radius > 0) || radius > 50) { if (statusEl) statusEl.textContent = 'vicinity: invalid residue or radius'; return; }",
    "      applyVicinity({ resi: resi, chain: chain, radius: radius });",
    "    });",
    "    var clearBtn = document.getElementById('clear-btn');",
    "    if (clearBtn) clearBtn.addEventListener('click', function(){ picked = []; setStatus(); restoreView(); viewer.zoomTo(); viewer.render(); post({ type: 'cleared' }); });",
    "    function applyCommand(c){",
    "      if (c.kind === 'pick_mode' && (c.mode === 'select' || c.mode === 'distance' || c.mode === 'angle' || c.mode === 'dihedral')) { setMode(c.mode); }",
    "      else if (c.kind === 'select' && c.atom && typeof c.atom.index === 'number') { var sa = null; for (var si = 0; si < atoms.length; si += 1) { if (atoms[si].index === c.atom.index) { sa = atoms[si]; break; } } if (sa) drawSelect(sa); }",
    "      else if (c.kind === 'deselect' && c.atom && typeof c.atom.index === 'number') { deselectAtom(c.atom); }",
    "      else if (c.kind === 'focus' && Number.isSafeInteger(c.resi)) { var fs = { resi: c.resi }; if (typeof c.chain === 'string' && c.chain) fs.chain = c.chain; if (model.selectedAtoms(fs).length) { viewer.zoomTo(fs); } else { viewer.zoomTo(); } viewer.render(); }",
    "      else if (c.kind === 'clear_vicinity') { restoreView(); viewer.zoomTo(); viewer.render(); }",
    "      else if (c.kind === 'vicinity' && c.vicinity && Number.isSafeInteger(c.vicinity.resi) && typeof c.vicinity.radius === 'number' && c.vicinity.radius > 0 && c.vicinity.radius <= 50) { applyVicinity({ resi: c.vicinity.resi, chain: (typeof c.vicinity.chain === 'string' ? c.vicinity.chain : ''), radius: c.vicinity.radius }); }",
    "      else if (c.kind === 'measure' && (c.mode === 'distance' || c.mode === 'angle' || c.mode === 'dihedral') && Array.isArray(c.atoms) && typeof c.value === 'number' && isFinite(c.value)) {",
    "        var coords = [];",
    "        for (var i = 0; i < c.atoms.length; i += 1) {",
    "          if (!c.atoms[i] || typeof c.atoms[i].index !== 'number') { coords = []; break; }",
    "          var found = null;",
    "          for (var j = 0; j < atoms.length; j += 1) { if (atoms[j].index === c.atoms[i].index) { found = atoms[j]; break; } }",
    "          if (found) coords.push(found);",
    "        }",
    "        if (coords.length === c.atoms.length && coords.length >= 2 && coords.length <= 4) drawMeasurement(c.mode, c.atoms, coords, c.value);",
    "      }",
    "    }",
    "    window.addEventListener('message', function(ev){",
    "      if (ev.source !== window.parent) return;",
    "      var d = ev.data;",
    "      if (!d || d.source !== 'magnolia.mol.host' || !d.command) return;",
    "      applyCommand(d.command);",
    "    });",
    "    setStatus();",
    "    replaying = true;",
    "    if (cfg.vicinity) { applyVicinity(cfg.vicinity); } else { viewer.zoomTo(); viewer.render(); }",
    "    if (Array.isArray(cfg.initialCommands) && cfg.initialCommands.length) {",
    "      for (var ic = 0; ic < cfg.initialCommands.length; ic += 1) { applyCommand(cfg.initialCommands[ic]); }",
    "      document.body.setAttribute('data-initial-commands', String(cfg.initialCommands.length));",
    "    }",
    "    replaying = false;",
    "    window.addEventListener('resize', function(){ if (viewer) { viewer.resize(); viewer.render(); } });",
    "    if (resetBtn) resetBtn.addEventListener('click', function(){ viewer.zoomTo(); viewer.render(); });",
    "  } catch (e) {",
    "    fail('3Dmol render error: ' + (e && e.message ? e.message : String(e)));",
    "  }",
    "})();",
    "</script>",
    "</body>",
    "</html>",
  ].join("\n");
}

/**
 * Pure RFC-4180-compatible CSV/TSV parser (no HTML injection).
 */
export function parseDelimitedTable(
  text: string,
  delimiter: "," | "\t",
  maxRows = 200,
): ParsedDelimitedTable {
  const rows: string[][] = [];
  let row: string[] = [];
  let cell = "";
  let inQuotes = false;

  for (let i = 0; i < text.length; i += 1) {
    const ch = text[i];
    if (inQuotes) {
      if (ch === '"') {
        if (text[i + 1] === '"') {
          cell += '"';
          i += 1;
        } else {
          inQuotes = false;
        }
      } else {
        cell += ch;
      }
      continue;
    }
    if (ch === '"') {
      inQuotes = true;
    } else if (ch === delimiter) {
      row.push(cell);
      cell = "";
    } else if (ch === "\n") {
      row.push(cell);
      rows.push(row);
      row = [];
      cell = "";
    } else if (ch !== "\r") {
      cell += ch;
    }
  }
  if (cell.length > 0 || row.length > 0) {
    row.push(cell);
    rows.push(row);
  }

  const nonEmpty = rows.filter((r) => r.length > 1 || (r.length === 1 && r[0] !== ""));
  if (nonEmpty.length === 0) {
    return { headers: [], rows: [], totalRows: 0, truncated: false };
  }
  const headers = nonEmpty[0];
  const body = nonEmpty.slice(1);
  const capped = body.slice(0, maxRows);
  return {
    headers,
    rows: capped,
    totalRows: body.length,
    truncated: body.length > capped.length,
  };
}
