import {
  buildTargetCommand,
  type BridgeTarget,
  type CommandSpec,
} from "./bridge.js";
import { assertSafeRelPath } from "./artifacts.js";
import { assertIdentifier } from "./watch.js";

export type MemoryTier = "entries" | "staging" | "skills";
// Delivery groups for the Knowledge tier (wire value stays "skills").
export type NotebookGroup = "always-on" | "on-demand" | "adopted" | "memory";
export type NotebookOrigin = "repo" | "project" | "user" | "hub";
export type StagingEntryAction =
  | "confirm"
  | "confirm_acknowledge"
  | "park"
  | "unpark"
  | "reject";
export type CollegiumObservePage =
  | "index"
  | "mine"
  | "library"
  | "inbox"
  | "health";

export interface NotebookCounts {
  readonly entries: number;
  readonly staging: number;
  readonly parked: number;
  readonly skills: number;
}

export interface NotebookEntrySummary {
  readonly id: string;
  readonly name: string;
  readonly tier: MemoryTier;
  readonly title: string;
  readonly entryType: string;
  readonly description: string;
  readonly confidence: number;
  readonly observationCount: number;
  readonly source: string;
  readonly created: string;
  readonly updated: string;
  readonly parked: boolean;
  readonly tags: readonly string[];
  readonly tools: readonly string[];
  readonly relPath: string;
  // P0: delivery group and origin. "memory" for entries/staging rows.
  readonly group: NotebookGroup;
  readonly origin: NotebookOrigin;
}

export interface ListNotebookResult {
  readonly ok: boolean;
  readonly checkedAt: string;
  readonly lane: string;
  readonly projectDir: string;
  readonly magnoliaDir: string;
  readonly tier: MemoryTier;
  readonly counts: NotebookCounts;
  readonly entries: readonly NotebookEntrySummary[];
  readonly message: string;
}

export interface ReadNotebookEntryResult {
  readonly ok: boolean;
  readonly lane: string;
  readonly tier: MemoryTier;
  readonly id: string;
  readonly name: string;
  readonly title: string;
  readonly entryType: string;
  readonly description: string;
  readonly confidence: number;
  readonly observationCount: number;
  readonly source: string;
  readonly created: string;
  readonly updated: string;
  readonly lastVerified: string;
  readonly parked: boolean;
  readonly tags: readonly string[];
  readonly tools: readonly string[];
  readonly sessions: readonly string[];
  readonly frontmatterJson: string;
  readonly bodyMarkdown: string;
  readonly rawMarkdown: string;
  readonly relPath: string;
  readonly message: string;
}

export interface ConflictCandidatePair {
  readonly bFilename: string;
  readonly bTier: string;
  readonly diffs: readonly string[];
}

export interface ActStagingEntryResult {
  readonly ok: boolean;
  readonly status: string;
  readonly action: StagingEntryAction;
  readonly entryId: string;
  readonly destPath: string;
  readonly message: string;
  readonly conflictCandidates: readonly ConflictCandidatePair[];
}

export interface CollegiumDraft {
  readonly draftId: string;
  readonly project: string;
  readonly lesson: string;
  readonly source: string;
  readonly createdAt: string;
}

export interface GetCollegiumStatusResult {
  readonly ok: boolean;
  readonly available: boolean;
  readonly configured: boolean;
  readonly profile: string;
  readonly profiles: readonly string[];
  readonly memberId: string;
  readonly serverUrl: string;
  readonly message: string;
  readonly drafts: readonly CollegiumDraft[];
}

export interface OpenCollegiumObserveResult {
  readonly ok: boolean;
  readonly url: string;
  readonly page: CollegiumObservePage;
  readonly memberId: string;
  readonly message: string;
}

export interface PreviewCollegiumDraftResult {
  readonly ok: boolean;
  readonly draftId: string;
  readonly project: string;
  readonly lesson: string;
  readonly excerpt: string;
  readonly command: string;
  readonly message: string;
}

const NOTEBOOK_COMMON_HEAD = [
  "import json, pathlib, shutil, sys",
  "from datetime import datetime, timezone",
  "",
  "repo_root = pathlib.Path(sys.argv[2])",
  "code_dir = repo_root / 'opencode_cc_mem'",
  "mem_src = code_dir / 'mcp-servers' / 'compchem-memory' / 'src'",
  "for p in (str(code_dir), str(mem_src)):",
  "    if p not in sys.path:",
  "        sys.path.insert(0, p)",
  "",
  "try:",
  "    import yaml",
  "except Exception:",
  "    yaml = None",
  "",
  "def _confined_file(fp, root_real):",
  "    try:",
  "        if fp.is_symlink() or not fp.is_file():",
  "            return False",
  "        rp = fp.resolve()",
  "        return rp == root_real or root_real in rp.parents",
  "    except OSError:",
  "        return False",
  "",
  "def _resolve_proj(lane_arg):",
  "    lane_name = (lane_arg or 'front').strip()",
  "    if not lane_name or '/' in lane_name or '\\\\' in lane_name or '..' in lane_name:",
  "        raise ValueError(f'invalid lane identifier: {lane_arg}')",
  "    try:",
  "        from router_runner import front",
  "        p = front.lane_project(None, lane_name)",
  "        return lane_name, pathlib.Path(p).resolve()",
  "    except Exception:",
  "        projects_real = (code_dir / 'projects').resolve()",
  "        cand = (projects_real / lane_name).resolve()",
  "        if cand != projects_real and projects_real not in cand.parents:",
  "            raise ValueError(f'lane path escapes projects root: {lane_arg}')",
  "        return lane_name, cand",
  "",
  "def _parse_doc(text):",
  "    fm = {}",
  "    body = text",
  "    if text.startswith('---\\n') or text.startswith('---\\r\\n'):",
  "        lines = text.splitlines(keepends=True)",
  "        end_idx = None",
  "        for idx in range(1, len(lines)):",
  "            if lines[idx].strip() == '---':",
  "                end_idx = idx",
  "                break",
  "        if end_idx is not None:",
  "            raw_fm = ''.join(lines[1:end_idx])",
  "            body = ''.join(lines[end_idx + 1:])",
  "            if yaml is not None:",
  "                try:",
  "                    loaded = yaml.safe_load(raw_fm)",
  "                    if isinstance(loaded, dict):",
  "                        fm = loaded",
  "                except Exception:",
  "                    fm = {}",
  "    return fm, body",
  "",
  "def _str_list(v):",
  "    if isinstance(v, list):",
  "        return [str(x) for x in v if x is not None]",
  "    if isinstance(v, str) and v.strip():",
  "        return [v.strip()]",
  "    return []",
  "",
  "def _num(v, default=0.5):",
  "    try:",
  "        return float(v) if v is not None else default",
  "    except (TypeError, ValueError):",
  "        return default",
  "",
  "def _int(v, default=0):",
  "    try:",
  "        return int(v) if v is not None else default",
  "    except (TypeError, ValueError):",
  "        return default",
  "",
  "def _skill_records(proj_dir):",
  "    records = []",
  "    seen_ids = set()",
  "    # P0: always-on doctrine first (AGENTS.md, rules/), then on-demand skills.",
  "    agents_md = code_dir / 'AGENTS.md'",
  "    if _confined_file(agents_md, code_dir.resolve()):",
  "        records.append(('agents:AGENTS.md', 'AGENTS.md', agents_md, 'AGENTS.md', 'agents', 'always-on', 'repo'))",
  "    rules_dir = code_dir / 'rules'",
  "    if not rules_dir.is_symlink() and rules_dir.is_dir():",
  "        rules_real = rules_dir.resolve()",
  "        for rf in sorted(rules_dir.glob('*.md'), key=lambda p: p.name):",
  "            if not _confined_file(rf, rules_real):",
  "                continue",
  "            sid = f'rule:{rf.stem}'",
  "            if sid in seen_ids:",
  "                continue",
  "            seen_ids.add(sid)",
  "            records.append((sid, rf.name, rf, f'rules/{rf.name}', 'rule', 'always-on', 'repo'))",
  "    roots = [",
  "        ('project', proj_dir / '.opencode' / 'skills'),",
  "        ('workspace', code_dir / '.opencode' / 'skills'),",
  "    ]",
  "    proj_opencode = proj_dir / '.opencode'",
  "    for scope, sdir in roots:",
  "        # A launcher-created .opencode symlink resolves to the repo copy; the",
  "        # workspace root already lists those files, so skip the duplicate.",
  "        if scope == 'project' and proj_opencode.is_symlink():",
  "            continue",
  "        if sdir.is_symlink() or not sdir.is_dir():",
  "            continue",
  "        sdir_real = sdir.resolve()",
  "        for child in sorted(sdir.iterdir(), key=lambda p: p.name):",
  "            if child.is_symlink() or not child.is_dir():",
  "                continue",
  "            skill_md = child / 'SKILL.md'",
  "            if not _confined_file(skill_md, sdir_real):",
  "                continue",
  "            sid = f'{scope}:{child.name}'",
  "            if sid in seen_ids:",
  "                continue",
  "            seen_ids.add(sid)",
  "            rel = f'{scope}/.opencode/skills/{child.name}/SKILL.md'",
  "            origin = 'project' if scope == 'project' else 'repo'",
  "            records.append((sid, child.name, skill_md, rel, scope, 'on-demand', origin))",
  "    return records",
  "",
  "def _tier_records(proj_dir, tier):",
  "    if tier == 'skills':",
  "        return _skill_records(proj_dir)",
  "    sub = 'entries' if tier == 'entries' else 'staging'",
  "    tdir = proj_dir / '.magnolia' / sub",
  "    out = []",
  "    if tdir.is_symlink() or not tdir.is_dir():",
  "        return out",
  "    tdir_real = tdir.resolve()",
  "    for f in sorted(tdir.glob('*.md'), key=lambda p: p.name, reverse=True):",
  "        if f.name == 'INDEX.md' or not _confined_file(f, tdir_real):",
  "            continue",
  "        out.append((f.name, f.name, f, f'.magnolia/{sub}/{f.name}', tier, 'memory', 'project'))",
  "    return out",
];

const NOTEBOOK_LIST_LINES = [
  ...NOTEBOOK_COMMON_HEAD,
  "lane_arg = sys.argv[3]",
  "tier = sys.argv[4] if len(sys.argv) > 4 else 'entries'",
  "query = sys.argv[5] if len(sys.argv) > 5 else ''",
  "if tier not in ('entries', 'staging', 'skills'):",
  "    tier = 'entries'",
  "checked_at = datetime.now(timezone.utc).isoformat()",
  "lane, proj_dir = _resolve_proj(lane_arg)",
  "mag_dir = proj_dir / '.magnolia'",
  "",
  "entries_recs = _tier_records(proj_dir, 'entries')",
  "staging_recs = _tier_records(proj_dir, 'staging')",
  "skills_recs = _tier_records(proj_dir, 'skills')",
  "parked_count = 0",
  "for _rec in staging_recs:",
  "    fp = _rec[2]",
  "    try:",
  "        fm, _ = _parse_doc(fp.read_text(encoding='utf-8', errors='replace'))",
  "        if fm.get('parked') is True:",
  "            parked_count += 1",
  "    except OSError:",
  "        pass",
  "",
  "tokens = [t.lower() for t in query.split() if t.strip()]",
  "active_recs = entries_recs if tier == 'entries' else (staging_recs if tier == 'staging' else skills_recs)",
  "items = []",
  "for sid, name, fp, rel, scope, group, origin in active_recs:",
  "    try:",
  "        raw = fp.read_text(encoding='utf-8', errors='replace')",
  "    except OSError:",
  "        continue",
  "    fm, body = _parse_doc(raw)",
  "    if tokens:",
  "        hay = (name + ' ' + raw).lower()",
  "        if not all(tok in hay for tok in tokens):",
  "            continue",
  "    title = str(fm.get('title') or fm.get('name') or pathlib.Path(name).stem)",
  "    etype = str(fm.get('type') or ('skill' if tier == 'skills' else 'note'))",
  "    desc = str(fm.get('description') or '')",
  "    if not desc:",
  "        for ln in body.splitlines():",
  "            s = ln.strip()",
  "            if s and not s.startswith('#'):",
  "                desc = s[:220]",
  "                break",
  "    tags = _str_list(fm.get('tags'))",
  "    tools = _str_list(fm.get('tools'))",
  "    src = str(fm.get('source') or fm.get('author') or scope)",
  "    items.append({",
  "        'id': sid,",
  "        'name': name,",
  "        'tier': tier,",
  "        'title': title,",
  "        'entryType': etype,",
  "        'description': desc[:260],",
  "        'confidence': _num(fm.get('confidence'), 0.5 if tier != 'skills' else 1.0),",
  "        'observationCount': _int(fm.get('observation_count'), 0),",
  "        'source': src,",
  "        'created': str(fm.get('created') or fm.get('date') or ''),",
  "        'updated': str(fm.get('updated') or fm.get('last_verified') or ''),",
  "        'parked': bool(fm.get('parked') is True),",
  "        'tags': tags,",
  "        'tools': tools,",
  "        'relPath': rel,",
  "        'group': group,",
  "        'origin': origin,",
  "    })",
  "",
  "if tier == 'skills':",
  "    _rank = {'always-on': 0, 'on-demand': 1, 'adopted': 2}",
  "    items.sort(key=lambda it: (_rank.get(it['group'], 9), it['name'].lower()))",
  "",
  "print(json.dumps({",
  "    'ok': True,",
  "    'checkedAt': checked_at,",
  "    'lane': lane,",
  "    'projectDir': str(proj_dir),",
  "    'magnoliaDir': str(mag_dir),",
  "    'tier': tier,",
  "    'counts': {",
  "        'entries': len(entries_recs),",
  "        'staging': len(staging_recs),",
  "        'parked': parked_count,",
  "        'skills': len(skills_recs),",
  "    },",
  "    'entries': items[:250],",
  "    'message': f'{len(items)} {tier} entry/entries in {lane}',",
  "}))",
];

export const NOTEBOOK_LIST_PY = NOTEBOOK_LIST_LINES.join("\n");

const NOTEBOOK_READ_LINES = [
  ...NOTEBOOK_COMMON_HEAD,
  "lane_arg = sys.argv[3]",
  "tier = sys.argv[4]",
  "entry_id = sys.argv[5]",
  "lane, proj_dir = _resolve_proj(lane_arg)",
  "",
  "def _empty_fail(msg):",
  "    print(json.dumps({",
  "        'ok': False,",
  "        'lane': lane,",
  "        'tier': tier,",
  "        'id': entry_id,",
  "        'name': entry_id,",
  "        'title': entry_id,",
  "        'entryType': 'note',",
  "        'description': '',",
  "        'confidence': 0.0,",
  "        'observationCount': 0,",
  "        'source': '',",
  "        'created': '',",
  "        'updated': '',",
  "        'lastVerified': '',",
  "        'parked': False,",
  "        'tags': [],",
  "        'tools': [],",
  "        'sessions': [],",
  "        'frontmatterJson': '{}',",
  "        'bodyMarkdown': '',",
  "        'rawMarkdown': '',",
  "        'relPath': '',",
  "        'message': msg,",
  "    }))",
  "    raise SystemExit(0)",
  "",
  "if tier not in ('entries', 'staging', 'skills'):",
  "    _empty_fail(f'Unknown tier: {tier}')",
  "",
  "match = None",
  "for rec in _tier_records(proj_dir, tier):",
  "    sid, name, fp, rel, scope = rec[:5]",
  "    if sid == entry_id or name == entry_id or rel == entry_id:",
  "        match = rec",
  "        break",
  "",
  "if match is None:",
  "    _empty_fail(f'Entry not found in {tier}: {entry_id}')",
  "",
  "sid, name, fp, rel, scope = match[:5]",
  "try:",
  "    raw = fp.read_text(encoding='utf-8', errors='replace')",
  "except OSError as exc:",
  "    _empty_fail(f'Failed to read {name}: {exc}')",
  "",
  "fm, body = _parse_doc(raw)",
  "sessions = _str_list(fm.get('observed_in_sessions'))",
  "if not sessions and fm.get('opencode_session_id'):",
  "    sessions = [str(fm.get('opencode_session_id'))]",
  "",
  "print(json.dumps({",
  "    'ok': True,",
  "    'lane': lane,",
  "    'tier': tier,",
  "    'id': sid,",
  "    'name': name,",
  "    'title': str(fm.get('title') or fm.get('name') or pathlib.Path(name).stem),",
  "    'entryType': str(fm.get('type') or ('skill' if tier == 'skills' else 'note')),",
  "    'description': str(fm.get('description') or ''),",
  "    'confidence': _num(fm.get('confidence'), 0.5 if tier != 'skills' else 1.0),",
  "    'observationCount': _int(fm.get('observation_count'), 0),",
  "    'source': str(fm.get('source') or fm.get('author') or scope),",
  "    'created': str(fm.get('created') or fm.get('date') or ''),",
  "    'updated': str(fm.get('updated') or ''),",
  "    'lastVerified': str(fm.get('last_verified') or ''),",
  "    'parked': bool(fm.get('parked') is True),",
  "    'tags': _str_list(fm.get('tags')),",
  "    'tools': _str_list(fm.get('tools')),",
  "    'sessions': sessions,",
  "    'frontmatterJson': json.dumps(fm, indent=2, default=str),",
  "    'bodyMarkdown': body.lstrip('\\r\\n'),",
  "    'rawMarkdown': raw,",
  "    'relPath': rel,",
  "    'message': f'Loaded {rel}',",
  "}))",
];

export const NOTEBOOK_READ_PY = NOTEBOOK_READ_LINES.join("\n");

const STAGING_ACT_LINES = [
  ...NOTEBOOK_COMMON_HEAD,
  "lane_arg = sys.argv[3]",
  "entry_id = sys.argv[4]",
  "action = sys.argv[5]",
  "lane, proj_dir = _resolve_proj(lane_arg)",
  "",
  "def _out(ok, status, msg, dest='', conflicts=None):",
  "    print(json.dumps({",
  "        'ok': ok,",
  "        'status': status,",
  "        'action': action,",
  "        'entryId': entry_id,",
  "        'destPath': dest,",
  "        'message': msg,",
  "        'conflictCandidates': conflicts or [],",
  "    }))",
  "    raise SystemExit(0)",
  "",
  "try:",
  "    from compchem_memory.contradictions import ConflictCandidatesError",
  "    from compchem_memory.storage import GLOBAL_BASE, backup_file",
  "    from compchem_memory.tiers.project import ProjectManager",
  "except Exception as exc:",
  "    _out(False, 'unavailable', f'compchem_memory unavailable: {exc}')",
  "",
  "staging_real = (proj_dir / '.magnolia' / 'staging').resolve()",
  "target = None",
  "for rec in _tier_records(proj_dir, 'staging'):",
  "    if rec[0] == entry_id:",
  "        target = rec[2]",
  "        break",
  "if target is None:",
  "    raw_cand = (proj_dir / '.magnolia' / 'staging' / entry_id)",
  "    if raw_cand.is_symlink():",
  "        _out(False, 'error', f'Refusing symlinked staging entry: {entry_id}')",
  "    _out(False, 'not_found', f'Staging entry not found: {entry_id}')",
  "if target.is_symlink() or staging_real not in target.resolve().parents:",
  "    _out(False, 'error', f'Staging entry escapes staging directory: {target.name}')",
  "",
  "mgr = ProjectManager(GLOBAL_BASE)",
  "",
  "if action in ('confirm', 'confirm_acknowledge'):",
  "    ack = (action == 'confirm_acknowledge')",
  "    try:",
  "        dest = mgr.confirm_staging(str(proj_dir), target.name, acknowledge=ack)",
  "        _out(True, 'confirmed', f'Confirmed to Project tier: {pathlib.Path(dest).name}', dest)",
  "    except ConflictCandidatesError as exc:",
  "        cands = []",
  "        for c in (exc.candidates or []):",
  "            b = c.get('b') if isinstance(c, dict) else {}",
  "            diffs = []",
  "            for pc in (c.get('param_conflicts') or []):",
  "                diffs.append(f\"{pc.get('param')}: staging={pc.get('a_values')} vs project={pc.get('b_values')}\")",
  "            cands.append({",
  "                'bFilename': str((b or {}).get('filename') or ''),",
  "                'bTier': str((b or {}).get('tier') or 'project'),",
  "                'diffs': diffs,",
  "            })",
  "        _out(False, 'conflict_hold', str(exc), '', cands)",
  "    except Exception as exc:",
  "        _out(False, 'error', str(exc))",
  "elif action in ('park', 'unpark'):",
  "    want_park = (action == 'park')",
  "    res_name = mgr.set_parked(str(proj_dir), target.name, want_park)",
  "    if res_name is None:",
  "        _out(False, 'not_found', f'Staging entry not found: {target.name}')",
  "    _out(True, 'parked' if want_park else 'unparked', ('Parked ' if want_park else 'Unparked ') + res_name)",
  "elif action == 'reject':",
  "    try:",
  "        backup_file(target, str(proj_dir))",
  "        arch_dir = proj_dir / '.magnolia' / 'archive'",
  "        arch_dir.mkdir(parents=True, exist_ok=True)",
  "        dest = arch_dir / target.name",
  "        if dest.exists():",
  "            ts = datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')",
  "            dest = arch_dir / f'{target.stem}_{ts}{target.suffix}'",
  "        shutil.move(str(target), str(dest))",
  "        try:",
  "            mgr._update_index(str(proj_dir))",
  "        except Exception:",
  "            pass",
  "        _out(True, 'rejected', f'Rejected and archived {target.name} to .magnolia/archive/', str(dest))",
  "    except Exception as exc:",
  "        _out(False, 'error', str(exc))",
  "else:",
  "    _out(False, 'invalid_action', f'Unsupported action: {action}')",
];

export const STAGING_ACT_PY = STAGING_ACT_LINES.join("\n");

const COLLEGIUM_PROBE_LINES = [
  "import json, os, pathlib, re, shutil, subprocess, sys",
  "",
  "mode = sys.argv[2]",
  "profile_arg = sys.argv[3] if len(sys.argv) > 3 else ''",
  "arg4 = sys.argv[4] if len(sys.argv) > 4 else 'index'",
  "",
  "def _find_cli():",
  "    cands = [os.environ.get('COLLEGIUM_BIN'), shutil.which('collegium'), str(pathlib.Path.home() / '.local' / 'bin' / 'collegium')]",
  "    for cand in cands:",
  "        if cand and pathlib.Path(cand).is_file():",
  "            return cand",
  "    return ''",
  "",
  "def _cli_python(cli_bin):",
  "    if cli_bin:",
  "        try:",
  "            first = pathlib.Path(cli_bin).read_text(encoding='utf-8', errors='replace').splitlines()[0].strip()",
  "            if first.startswith('#!'):",
  "                toks = first[2:].strip().split()",
  "                if toks:",
  "                    exe = shutil.which(toks[1]) if toks[0].endswith('/env') and len(toks) > 1 else toks[0]",
  "                    if exe and pathlib.Path(exe).is_file() and 'python' in pathlib.Path(exe).name.lower():",
  "                        return exe",
  "        except Exception:",
  "            pass",
  "    return sys.executable",
  "",
  "def _profiles():",
  "    pdir = pathlib.Path.home() / '.config' / 'collegium' / 'profiles'",
  "    if not pdir.is_dir():",
  "        return []",
  "    return sorted(p.stem for p in pdir.glob('*.json') if p.is_file() and not p.is_symlink())",
  "",
  "def _load_profile_meta(name):",
  "    p = pathlib.Path.home() / '.config' / 'collegium' / 'profiles' / f'{name}.json'",
  "    if p.is_symlink() or not p.is_file():",
  "        return None",
  "    try:",
  "        d = json.loads(p.read_text(encoding='utf-8'))",
  "        return {",
  "            'memberId': str(d.get('member_id') or d.get('member') or ''),",
  "            'serverUrl': str(d.get('server_url') or d.get('url') or ''),",
  "            'kind': str(d.get('kind') or 'member'),",
  "        }",
  "    except Exception:",
  "        return None",
  "",
  "def _parse_drafts_stdout(stdout):",
  "    drafts = []",
  "    pat = re.compile(r'^(\\S+)\\s+project\\s+(\\S+)\\s+drafted\\s+([0-9-]+\\s+[0-9:]+\\s+UTC)\\s+kept\\s+until\\s+([0-9-]+)$')",
  "    for raw in stdout.splitlines():",
  "        m = pat.match(raw.strip())",
  "        if not m:",
  "            continue",
  "        drafts.append({",
  "            'draftId': m.group(1),",
  "            'project': m.group(2),",
  "            'lesson': 'Prepared draft (click Preview to inspect before typing send in terminal)',",
  "            'source': f'kept until {m.group(4)}',",
  "            'createdAt': m.group(3),",
  "        })",
  "    return drafts",
  "",
  "cli_bin = _find_cli()",
  "profiles = _profiles()",
  "active_profile = profile_arg or os.environ.get('COLLEGIUM_PROFILE') or ('default' if 'default' in profiles else (profiles[0] if profiles else 'default'))",
  "",
  "if mode == 'status':",
  "    meta = _load_profile_meta(active_profile)",
  "    drafts = []",
  "    if cli_bin and meta is not None:",
  "        try:",
  "            cp = subprocess.run([cli_bin, '--profile', active_profile, 'drafts', 'list'], capture_output=True, text=True, timeout=5)",
  "            if cp.returncode == 0 and cp.stdout:",
  "                drafts = _parse_drafts_stdout(cp.stdout)[:50]",
  "        except Exception:",
  "            pass",
  "    msg = ''",
  "    if not cli_bin:",
  "        msg = 'collegium CLI not installed'",
  "    elif meta is None:",
  "        msg = f\"No signed-in Collegium profile '{active_profile}' (~/.config/collegium/profiles/{active_profile}.json). Run 'collegium join' or 'collegium login'.\"",
  "    else:",
  "        msg = f\"Signed in as {meta['memberId'] or active_profile} ({meta['serverUrl']})\"",
  "    print(json.dumps({",
  "        'ok': True,",
  "        'available': bool(cli_bin),",
  "        'configured': meta is not None,",
  "        'profile': active_profile,",
  "        'profiles': profiles,",
  "        'memberId': meta['memberId'] if meta else '',",
  "        'serverUrl': meta['serverUrl'] if meta else '',",
  "        'message': msg,",
  "        'drafts': drafts,",
  "    }))",
  "elif mode == 'observe':",
  "    meta = _load_profile_meta(active_profile)",
  "    if meta is None:",
  "        print(json.dumps({'ok': False, 'url': '', 'page': arg4, 'memberId': '', 'message': f\"No signed-in profile '{active_profile}'; run 'collegium login' first.\"}))",
  "        raise SystemExit(0)",
  "    if meta['kind'] in ('agent', 'tool'):",
  "        print(json.dumps({'ok': False, 'url': '', 'page': arg4, 'memberId': meta['memberId'], 'message': 'Observatory requires a person profile (not agent/tool).'}))",
  "        raise SystemExit(0)",
  "    col_py = _cli_python(cli_bin)",
  "    helper = '\\n'.join([",
  "        'import json, sys',",
  "        'from collegium import cli as _ccli',",
  "        'name, page = sys.argv[1], sys.argv[2]',",
  "        'prof = _ccli.load_profile(name)',",
  "        'tok = _ccli.token_of(prof, name)',",
  "        'with _ccli.Client(prof.server_url, tok, **_ccli._trust(prof)) as client:',",
  "        '    ticket = client.observe_ticket(page).ticket',",
  "        'url = f\"{prof.server_url.rstrip(\"/\")}/observe/enter/{ticket}\"',",
  "        'print(json.dumps({\"ok\": True, \"url\": url}))',",
  "    ])",
  "    try:",
  "        cp = subprocess.run([col_py, '-', active_profile, arg4], input=helper, capture_output=True, text=True, timeout=10)",
  "        if cp.returncode != 0:",
  "            raise RuntimeError((cp.stderr or cp.stdout or f'exited {cp.returncode}').strip())",
  "        res = json.loads((cp.stdout or '{}').strip().splitlines()[-1])",
  "        url = str(res.get('url') or '')",
  "        if not (url.startswith('https://') or url.startswith('http://')):",
  "            raise RuntimeError('Observatory URL must be http(s)')",
  "        print(json.dumps({'ok': True, 'url': url, 'page': arg4, 'memberId': meta['memberId'], 'message': f'Opened Observatory ({arg4}) in browser'}))",
  "    except Exception as exc:",
  "        print(json.dumps({'ok': False, 'url': '', 'page': arg4, 'memberId': meta['memberId'], 'message': str(exc)}))",
  "elif mode == 'preview_draft':",
  "    meta = _load_profile_meta(active_profile)",
  "    prof_flag = f'--profile {active_profile} ' if active_profile != 'default' else ''",
  "    cmd_hint = f'collegium {prof_flag}share --draft {arg4}'",
  "    if meta is None:",
  "        print(json.dumps({'ok': False, 'draftId': arg4, 'project': '', 'lesson': '', 'excerpt': '', 'command': cmd_hint, 'message': f\"No signed-in profile '{active_profile}'.\"}))",
  "        raise SystemExit(0)",
  "    col_py = _cli_python(cli_bin)",
  "    helper = '\\n'.join([",
  "        'import json, sys',",
  "        'from collegium import cli as _ccli, cli_member as _cmem, drafts as _cdrafts',",
  "        'name, draft_id = sys.argv[1], sys.argv[2]',",
  "        'prof = _ccli.load_profile(name)',",
  "        'holders = _cmem.draft_holders(name, prof)',",
  "        'holder = next((h for h in holders if _cdrafts.holds(h, draft_id)), name)',",
  "        'd = _cdrafts.read_draft(holder, draft_id, profile=prof)',",
  "        'cmd = _cdrafts.share_hint(name, prof, draft_id)',",
  "        'print(json.dumps({\"ok\": True, \"project\": str(d.project_id), \"lesson\": str(d.lesson), \"excerpt\": str(d.text)[:4000], \"command\": str(cmd)}))',",
  "    ])",
  "    try:",
  "        cp = subprocess.run([col_py, '-', active_profile, arg4], input=helper, capture_output=True, text=True, timeout=8)",
  "        if cp.returncode != 0:",
  "            raise RuntimeError((cp.stderr or cp.stdout or f'exited {cp.returncode}').strip())",
  "        res = json.loads((cp.stdout or '{}').strip().splitlines()[-1])",
  "        print(json.dumps({",
  "            'ok': True,",
  "            'draftId': arg4,",
  "            'project': str(res.get('project') or ''),",
  "            'lesson': str(res.get('lesson') or ''),",
  "            'excerpt': str(res.get('excerpt') or ''),",
  "            'command': str(res.get('command') or cmd_hint),",
  "            'message': 'Run the command below in your terminal and type send to publish (H1 enforced).',",
  "        }))",
  "    except Exception as exc:",
  "        print(json.dumps({'ok': False, 'draftId': arg4, 'project': '', 'lesson': '', 'excerpt': '', 'command': cmd_hint, 'message': str(exc)}))",
];

export const COLLEGIUM_PROBE_PY = COLLEGIUM_PROBE_LINES.join("\n");

export function assertEntryId(entryId: string): string {
  const trimmed = entryId.trim();
  if (!trimmed || trimmed.includes("\0") || trimmed.includes("..") || trimmed.includes("\\")) {
    throw new Error("Invalid notebook entryId");
  }
  if (trimmed.length > 260) {
    throw new Error("entryId exceeds maximum length");
  }
  if (trimmed.startsWith("/")) {
    throw new Error("entryId must not start with '/'");
  }
  // Allow `workspace:foo`, `project:foo`, `rule:foo`, or safe relative filename without `..`
  if (
    trimmed.includes("/") &&
    !trimmed.startsWith("project:") &&
    !trimmed.startsWith("workspace:") &&
    !trimmed.startsWith("rule:")
  ) {
    assertSafeRelPath(trimmed);
  }
  return trimmed;
}

export function buildListNotebookSpec(
  target: BridgeTarget,
  params: {
    readonly lane?: string;
    readonly tier?: MemoryTier;
    readonly query?: string;
  },
): CommandSpec {
  const lane = params.lane ? assertIdentifier(params.lane, "lane") : "front";
  const tier: MemoryTier = params.tier || "entries";
  const query = (params.query || "").replace(/[\0\r\n]+/g, " ").trim().slice(0, 200);
  return buildTargetCommand(
    target,
    [target.pythonBin, "-", "stdin", target.repoRoot, lane, tier, query],
    { requirePty: false, stdinText: NOTEBOOK_LIST_PY },
  );
}

export function buildReadNotebookEntrySpec(
  target: BridgeTarget,
  params: {
    readonly lane?: string;
    readonly tier: MemoryTier;
    readonly entryId: string;
  },
): CommandSpec {
  const lane = params.lane ? assertIdentifier(params.lane, "lane") : "front";
  const entryId = assertEntryId(params.entryId);
  return buildTargetCommand(
    target,
    [target.pythonBin, "-", "stdin", target.repoRoot, lane, params.tier, entryId],
    { requirePty: false, stdinText: NOTEBOOK_READ_PY },
  );
}

export function buildActStagingEntrySpec(
  target: BridgeTarget,
  params: {
    readonly lane?: string;
    readonly entryId: string;
    readonly action: StagingEntryAction;
  },
): CommandSpec {
  const lane = params.lane ? assertIdentifier(params.lane, "lane") : "front";
  const entryId = assertEntryId(params.entryId);
  return buildTargetCommand(
    target,
    [target.pythonBin, "-", "stdin", target.repoRoot, lane, entryId, params.action],
    { requirePty: false, stdinText: STAGING_ACT_PY },
  );
}

export function buildCollegiumStatusSpec(
  target: BridgeTarget,
  params: { readonly profile?: string },
): CommandSpec {
  const profile = params.profile ? assertIdentifier(params.profile, "profile") : "";
  return buildTargetCommand(
    target,
    [target.pythonBin, "-", "stdin", "status", profile],
    { requirePty: false, stdinText: COLLEGIUM_PROBE_PY },
  );
}

export function buildOpenCollegiumObserveSpec(
  target: BridgeTarget,
  params: {
    readonly profile?: string;
    readonly page: CollegiumObservePage;
  },
): CommandSpec {
  const profile = params.profile ? assertIdentifier(params.profile, "profile") : "";
  return buildTargetCommand(
    target,
    [target.pythonBin, "-", "stdin", "observe", profile, params.page],
    { requirePty: false, stdinText: COLLEGIUM_PROBE_PY },
  );
}

// Collegium H1 boundary: never bypasses Collegium's typed terminal word check
// (--draft forbids --yes); previews the stored draft locally and returns the
// exact terminal command for the human operator to run and type confirmation.
export function buildPreviewCollegiumDraftSpec(
  target: BridgeTarget,
  params: {
    readonly profile?: string;
    readonly draftId: string;
  },
): CommandSpec {
  const draftId = assertIdentifier(params.draftId, "draftId");
  const profile = params.profile ? assertIdentifier(params.profile, "profile") : "";
  return buildTargetCommand(
    target,
    [target.pythonBin, "-", "stdin", "preview_draft", profile, draftId],
    { requirePty: false, stdinText: COLLEGIUM_PROBE_PY },
  );
}

export function parseLastJsonLine(stdout: string, label: string): Record<string, unknown> {
  const trimmed = stdout.trim();
  if (!trimmed) {
    throw new Error(`${label} returned empty stdout`);
  }
  const lastLine = trimmed.split(/\r?\n/).pop() || trimmed;
  return JSON.parse(lastLine) as Record<string, unknown>;
}
