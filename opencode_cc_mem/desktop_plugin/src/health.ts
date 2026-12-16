export type HealthState = "up" | "down" | "disabled" | "na";
export type WorkspaceMode = "front" | "lane" | "outside";

export interface SubsystemHealth {
  readonly state: HealthState;
  readonly label: string;
  readonly detail: string;
}

export interface HealthProbeResult {
  readonly ok: boolean;
  readonly checkedAt: string;
  readonly workspaceMode: WorkspaceMode;
  readonly workspaceLabel: string;
  readonly tools: SubsystemHealth;
  readonly memory: SubsystemHealth;
  readonly perspicacite: SubsystemHealth;
  readonly cluster: SubsystemHealth;
  readonly detail: string;
}

const HEALTH_PROBE_LINES = [
  "import importlib.util, json, os, pathlib, shutil, socket, sys, urllib.error, urllib.parse, urllib.request",
  "from datetime import datetime, timezone",
  "",
  "cwd = pathlib.Path.cwd()",
  "def _normalize_session_dir(raw):",
  "    s = (raw or '').strip()",
  "    if not s:",
  "        return ''",
  "    slashes = s.replace('\\\\', '/')",
  "    low = slashes.lower()",
  "    for prefix in ('//wsl.localhost/', '//wsl$/'):",
  "        if low.startswith(prefix):",
  "            rest = slashes[len(prefix):]",
  "            parts = rest.split('/', 1)",
  "            if len(parts) == 2 and parts[1]:",
  "                return '/' + parts[1]",
  "            return ''",
  "    return s",
  "session_dir = _normalize_session_dir(sys.argv[2] if len(sys.argv) > 2 else '')",
  "serve_cfg_arg = sys.argv[3] if len(sys.argv) > 3 else ''",
  "",
  "def _direct_workspace():",
  "    if not session_dir:",
  "        return None",
  "    try:",
  "        s_real = pathlib.Path(session_dir).resolve()",
  "    except OSError:",
  "        return None",
  "    projects_root = cwd / 'projects'",
  "    front_dir = projects_root / 'front'",
  "    try:",
  "        f_real = front_dir.resolve()",
  "        if s_real == f_real or f_real in s_real.parents:",
  "            return {'workspaceMode': 'front', 'workspaceLabel': 'Front Desk', 'project': 'front'}",
  "    except OSError:",
  "        pass",
  "    if projects_root.is_dir():",
  "        for child in projects_root.iterdir():",
  "            try:",
  "                c_real = child.resolve()",
  "            except OSError:",
  "                continue",
  "            if child.name == 'front':",
  "                continue",
  "            if s_real == c_real or c_real in s_real.parents:",
  "                return {'workspaceMode': 'lane', 'workspaceLabel': f'Dev: {child.name}', 'project': child.name}",
  "    return None",
  "",
  "def _is_under_projects():",
  "    return _direct_workspace() is not None",
  "",
  "def _session_project():",
  "    ws = _direct_workspace()",
  "    if not ws:",
  "        return ''",
  "    return ws.get('project') or ''",
  "",
  "def _read_json_file(path):",
  "    try:",
  "        if path is not None and path.is_file():",
  "            data = json.loads(path.read_text(encoding='utf-8'))",
  "            return data if isinstance(data, dict) else {}",
  "    except Exception:",
  "        return {}",
  "    return {}",
  "",
  "def _servers(cfg):",
  "    mcp = cfg.get('mcp') if isinstance(cfg.get('mcp'), dict) else {}",
  "    servers = mcp.get('servers') if isinstance(mcp.get('servers'), dict) else mcp",
  "    return dict(servers) if isinstance(servers, dict) else {}",
  "",
  "def _merge_cfg(base, overlay):",
  "    merged = dict(base)",
  "    overlay_servers = _servers(overlay)",
  "    if overlay_servers:",
  "        mcp = dict(merged.get('mcp') or {}) if isinstance(merged.get('mcp'), dict) else {}",
  "        base_servers = mcp.get('servers') if isinstance(mcp.get('servers'), dict) else mcp",
  "        base_servers = dict(base_servers) if isinstance(base_servers, dict) else {}",
  "        base_servers.update(overlay_servers)",
  "        mcp['servers'] = base_servers",
  "        merged['mcp'] = mcp",
  "    return merged",
  "",
  "def _resolve_workspace(cfg):",
  "    return _direct_workspace()",
  "",
  "def load_cfg():",
  "    serve_path = pathlib.Path(serve_cfg_arg) if serve_cfg_arg else None",
  "    serve = _read_json_file(serve_path) if serve_path else {}",
  "    session_path = (pathlib.Path(session_dir) / 'opencode.json') if (session_dir and _is_under_projects()) else None",
  "    session = _read_json_file(session_path) if session_path else {}",
  "    merged = _merge_cfg(serve, session)",
  "    cfg_path = str(session_path) if session else (str(serve_path) if serve else '')",
  "    return merged, cfg_path",
  "",
  "def get_mcp(cfg, name):",
  "    mcp = cfg.get('mcp')",
  "    if not isinstance(mcp, dict):",
  "        return None",
  "    servers = mcp.get('servers') if isinstance(mcp.get('servers'), dict) else mcp",
  "    entry = servers.get(name) if isinstance(servers, dict) else None",
  "    return entry if isinstance(entry, dict) else None",
  "",
  "def is_disabled(entry):",
  "    if not entry:",
  "        return False",
  "    return entry.get('disabled') is True or entry.get('enabled') is False",
  "",
  "class _NoRedirect(urllib.request.HTTPRedirectHandler):",
  "    def redirect_request(self, req, fp, code, msg, headers, newurl):",
  "        return None",
  "",
  "_LOOPBACK = {'127.0.0.1', 'localhost', '::1'}",
  "",
  "def http_up(url, expect_2xx=False, headers=None):",
  "    if not isinstance(url, str) or not url.strip():",
  "        return False, 'missing URL'",
  "    parsed = urllib.parse.urlparse(url.strip())",
  "    host = (parsed.hostname or '').lower()",
  "    if parsed.scheme not in ('http', 'https') or host not in _LOOPBACK:",
  "        return False, f'blocked non-loopback/scheme URL: {parsed.scheme or \"?\"}://{host or \"?\"}'",
  "    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())",
  "    req = urllib.request.Request(url.strip(), method='GET', headers=headers or {})",
  "    try:",
  "        with opener.open(req, timeout=1.5) as resp:",
  "            ok = (200 <= resp.status < 300) if expect_2xx else (200 <= resp.status < 500)",
  "            return ok, f'HTTP {resp.status}'",
  "    except urllib.error.HTTPError as e:",
  "        ok = (200 <= e.code < 300) if expect_2xx else (200 <= e.code < 500)",
  "        return ok, f'HTTP {e.code}'",
  "    except Exception as e:",
  "        return False, str(getattr(e, 'reason', e))",
  "",
  "def _tools_health(url, project, entry):",
  "    # Shared daemon: probe the health route with the exact project identity",
  "    # from the config (the header value itself, or the /p/<name>/mcp route)",
  "    # and require 2xx.",
  "    headers = entry.get('headers') if isinstance(entry, dict) else None",
  "    header_val = ''",
  "    if isinstance(headers, dict):",
  "        for key, value in headers.items():",
  "            if str(key).lower() == 'x-magnolia-project-dir' and isinstance(value, str) and value.strip():",
  "                header_val = value.strip()",
  "                break",
  "    route_proj = ''",
  "    try:",
  "        parts = [p for p in urllib.parse.urlparse(url).path.split('/') if p]",
  "        if len(parts) == 3 and parts[0] == 'p' and parts[2] == 'mcp':",
  "            route_proj = parts[1]",
  "    except Exception:",
  "        route_proj = ''",
  "    parsed = urllib.parse.urlparse(url)",
  "    if header_val:",
  "        health_url = f'{parsed.scheme}://{parsed.netloc}/health'",
  "        return http_up(health_url, expect_2xx=True, headers={'X-Magnolia-Project-Dir': header_val})",
  "    if route_proj:",
  "        health_url = f'{parsed.scheme}://{parsed.netloc}/p/{urllib.parse.quote(route_proj, safe=\"\")}/health'",
  "        return http_up(health_url, expect_2xx=True)",
  "    return http_up(url, expect_2xx=False)",
  "",
  "cfg, cfg_path = load_cfg()",
  "project = _session_project()",
  "",
  "try:",
  "    tools_entry = get_mcp(cfg, 'compchem-tools')",
  "    if tools_entry is None:",
  "        tools = {'state': 'na', 'label': 'Tools', 'detail': 'Not configured for this project'}",
  "    elif is_disabled(tools_entry):",
  "        tools = {'state': 'disabled', 'label': 'Tools', 'detail': 'Disabled in opencode.json'}",
  "    else:",
  "        t_url = tools_entry.get('url')",
  "        if not isinstance(t_url, str) or not t_url.strip():",
  "            tools = {'state': 'na', 'label': 'Tools', 'detail': 'No URL for this project'}",
  "        else:",
  "            up, msg = _tools_health(t_url.strip(), project, tools_entry)",
  "            tools = {'state': 'up' if up else 'down', 'label': 'Tools', 'detail': f'{t_url.strip()} ({msg})'}",
  "except Exception as exc:",
  "    tools = {'state': 'down', 'label': 'Tools', 'detail': str(exc)}",
  "",
  "try:",
  "    mem_entry = get_mcp(cfg, 'compchem-memory')",
  "    if mem_entry is None:",
  "        memory = {'state': 'na', 'label': 'Memory', 'detail': 'Not configured for this project'}",
  "    elif is_disabled(mem_entry):",
  "        memory = {'state': 'disabled', 'label': 'Memory', 'detail': 'Disabled in opencode.json'}",
  "    elif not project:",
  "        memory = {'state': 'na', 'label': 'Memory', 'detail': 'No Magnolia project for this session'}",
  "    else:",
  "        env = mem_entry.get('environment') if isinstance(mem_entry.get('environment'), dict) else {}",
  "        cmd = mem_entry.get('command') if isinstance(mem_entry, dict) else None",
  "        cmd_ok = True",
  "        if isinstance(cmd, list) and cmd:",
  "            exe = str(cmd[0])",
  "            cmd_ok = pathlib.Path(exe).is_file() or bool(shutil.which(exe))",
  "        proj_dir = pathlib.Path(session_dir).resolve()",
  "        mem_src = cwd / 'mcp-servers' / 'compchem-memory' / 'src'",
  "        if mem_src.is_dir() and str(mem_src) not in sys.path:",
  "            sys.path.insert(0, str(mem_src))",
  "        spec = importlib.util.find_spec('compchem_memory')",
  "        store_ok = (proj_dir / '.magnolia').is_dir()",
  "        model = env.get('MAGNOLIA_MEMORY_MODEL') if isinstance(env.get('MAGNOLIA_MEMORY_MODEL'), str) else ''",
  "        if spec and store_ok and cmd_ok:",
  "            detail = f'Ready ({model})' if model else 'Ready (memory model unset)'",
  "            memory = {'state': 'up', 'label': 'Memory', 'detail': detail}",
  "        else:",
  "            why = []",
  "            if not cmd_ok: why.append('command missing')",
  "            if not spec: why.append('package missing')",
  "            if not store_ok: why.append('.magnolia missing')",
  "            memory = {'state': 'down', 'label': 'Memory', 'detail': ', '.join(why)}",
  "except Exception as exc:",
  "    memory = {'state': 'down', 'label': 'Memory', 'detail': str(exc)}",
  "",
  "try:",
  "    persp_entry = get_mcp(cfg, 'perspicacite')",
  "    if persp_entry is None:",
  "        persp = {'state': 'na', 'label': 'Perspicacite', 'detail': 'Not configured for this project'}",
  "    elif persp_entry and is_disabled(persp_entry):",
  "        persp = {'state': 'disabled', 'label': 'Perspicacite', 'detail': 'Disabled in opencode.json'}",
  "    else:",
  "        p_url = (persp_entry or {}).get('url')",
  "        p_url = p_url.strip() if isinstance(p_url, str) and p_url.strip() else 'http://127.0.0.1:8000/mcp'",
  "        parsed_p = urllib.parse.urlparse(p_url)",
  "        clean_path = parsed_p.path.rstrip('/')",
  "        if clean_path.endswith('/mcp'):",
  "            health_path = clean_path[:-4] + '/api/health'",
  "            health_url = urllib.parse.urlunparse(parsed_p._replace(path=health_path, query='', fragment=''))",
  "            up, msg = http_up(health_url, expect_2xx=True)",
  "            if not up and msg in ('HTTP 404', 'HTTP 405'):",
  "                up, msg = http_up(p_url, expect_2xx=False)",
  "        else:",
  "            up, msg = http_up(p_url, expect_2xx=False)",
  "        persp = {'state': 'up' if up else 'down', 'label': 'Perspicacite', 'detail': f'{p_url} ({msg})'}",
  "except Exception as exc:",
  "    persp = {'state': 'down', 'label': 'Perspicacite', 'detail': str(exc)}",
  "",
  "try:",
  "    tun_env = pathlib.Path(os.environ.get('HPC_TUNNEL_ENV') or os.path.expanduser('~/.config/magnolia/hpc_tunnel.env'))",
  "    tun_up = False",
  "    tun_port = int(os.environ.get('MAGNOLIA_CLUSTER_PORT') or '1080')",
  "    try:",
  "        with socket.create_connection(('127.0.0.1', tun_port), timeout=0.5):",
  "            tun_up = True",
  "    except OSError:",
  "        tun_up = False",
  "    if tun_up:",
  "        cluster = {'state': 'up', 'label': 'Cluster', 'detail': f'SOCKS5 127.0.0.1:{tun_port} listening'}",
  "    elif tun_env.is_file():",
  "        cluster = {'state': 'down', 'label': 'Cluster', 'detail': f'{tun_env.name} present, :{tun_port} closed'}",
  "    else:",
  "        cluster = {'state': 'na', 'label': 'Cluster', 'detail': 'hpc_tunnel.env not configured'}",
  "except Exception as exc:",
  "    cluster = {'state': 'down', 'label': 'Cluster', 'detail': str(exc)}",
  "",
  "out = {",
  "    'checkedAt': datetime.now(timezone.utc).isoformat(timespec='seconds'),",
  "    'configPath': cfg_path,",
  "    'workspace': _resolve_workspace(cfg),",
  "    'tools': tools,",
  "    'memory': memory,",
  "    'perspicacite': persp,",
  "    'cluster': cluster,",
  "}",
  "print(json.dumps(out))",
];

export const HEALTH_PROBE_PY = HEALTH_PROBE_LINES.join("\n");
// Keep HEALTH_PROBE_PY strictly ASCII because `btoa()` throws on non-Latin1 chars.
export const HEALTH_PROBE_B64 = btoa(HEALTH_PROBE_PY);
export const HEALTH_BOOTSTRAP_EXPR =
  "import base64,sys;exec(base64.b64decode(sys.argv[1]))";

function resolveLexicalPosix(raw: string): string {
  let s = raw.trim().replace(/\\/g, "/");
  // Strip Windows WSL UNC prefix (`//wsl.localhost/<distro>` or `//wsl$/<distro>`).
  s = s.replace(/^\/\/wsl(?:\.localhost|\$)\/[^/]+/i, "");
  const isAbs = s.startsWith("/");
  const stack: string[] = [];
  for (const part of s.split("/")) {
    if (!part || part === ".") continue;
    if (part === "..") {
      if (stack.length > 0 && stack[stack.length - 1] !== "..") {
        stack.pop();
      } else if (!isAbs) {
        stack.push("..");
      }
      continue;
    }
    stack.push(part);
  }
  if (isAbs) return `/${stack.join("/")}`;
  return stack.join("/") || ".";
}

export interface WorkspaceInfo {
  readonly workspaceMode: WorkspaceMode;
  readonly workspaceLabel: string;
  /** Magnolia project name, "" when the session is outside any project. */
  readonly project: string;
}

export function classifyWorkspace(
  repoRoot: string,
  sessionDirectory?: string,
): WorkspaceInfo {
  const rawDir = (sessionDirectory || "").trim();
  if (!rawDir) {
    return { workspaceMode: "outside", workspaceLabel: "No Session", project: "" };
  }
  const dir = resolveLexicalPosix(rawDir);
  const root = repoRoot.trim() ? resolveLexicalPosix(repoRoot) : "";

  if (root && root !== "/") {
    const frontDir = `${root}/opencode_cc_mem/projects/front`;
    if (dir === frontDir || dir.startsWith(`${frontDir}/`)) {
      return { workspaceMode: "front", workspaceLabel: "Front Desk", project: "front" };
    }
    const projectsDir = `${root}/opencode_cc_mem/projects`;
    if (dir.startsWith(`${projectsDir}/`)) {
      const rest = dir.slice(projectsDir.length + 1);
      const lane = rest.split("/")[0] || "";
      if (lane) {
        return { workspaceMode: "lane", workspaceLabel: `Dev: ${lane}`, project: lane };
      }
    }
  }

  // Fallback for canonical worktrees, symlinked project_magnolia-data stores, or missing renderer repoRoot.
  const frontMatch = dir.match(
    /(?:^|\/)(?:opencode_cc_mem|project_magnolia-data)\/projects\/front(?:\/|$)/,
  );
  if (frontMatch) {
    return { workspaceMode: "front", workspaceLabel: "Front Desk", project: "front" };
  }
  const laneMatch = dir.match(
    /(?:^|\/)(?:opencode_cc_mem|project_magnolia-data)\/projects\/([^/]+)(?:\/|$)/,
  );
  if (laneMatch && laneMatch[1]) {
    return {
      workspaceMode: "lane",
      workspaceLabel: `Dev: ${laneMatch[1]}`,
      project: laneMatch[1],
    };
  }

  return { workspaceMode: "outside", workspaceLabel: "Dev Mode", project: "" };
}

/** Project name from a probe result that predates the `project` field. */
export function projectFromWorkspaceLabel(
  workspaceMode: WorkspaceMode,
  workspaceLabel: string,
): string {
  if (workspaceMode === "front") return "front";
  if (workspaceMode === "lane" && workspaceLabel.startsWith("Dev: ")) {
    return workspaceLabel.slice(5).trim();
  }
  return "";
}

function asSubsystem(raw: unknown, fallbackLabel: string): SubsystemHealth {
  if (raw && typeof raw === "object") {
    const obj = raw as Record<string, unknown>;
    const state =
      obj.state === "up" ||
      obj.state === "down" ||
      obj.state === "disabled" ||
      obj.state === "na"
        ? obj.state
        : "down";
    const label = typeof obj.label === "string" && obj.label ? obj.label : fallbackLabel;
    const detail = typeof obj.detail === "string" ? obj.detail : "unknown";
    return { state, label, detail };
  }
  return { state: "down", label: fallbackLabel, detail: "Probe returned no status" };
}

export function parseHealthProbeStdout(
  stdout: string,
  repoRoot: string,
  sessionDirectory?: string,
): HealthProbeResult {
  let workspace = classifyWorkspace(repoRoot, sessionDirectory);
  const trimmed = stdout.trim();
  if (!trimmed) {
    throw new Error("Health probe returned empty stdout");
  }
  const lastLine = trimmed.split(/\r?\n/).pop() || trimmed;
  const parsed = JSON.parse(lastLine) as Record<string, unknown>;
  if (
    workspace.workspaceMode === "outside" &&
    parsed.workspace &&
    typeof parsed.workspace === "object"
  ) {
    const ws = parsed.workspace as Record<string, unknown>;
    if (
      (ws.workspaceMode === "front" || ws.workspaceMode === "lane") &&
      typeof ws.workspaceLabel === "string" &&
      ws.workspaceLabel
    ) {
      workspace = {
        workspaceMode: ws.workspaceMode,
        workspaceLabel: ws.workspaceLabel,
        project: projectFromWorkspaceLabel(ws.workspaceMode, ws.workspaceLabel),
      };
    }
  }
  const tools = asSubsystem(parsed.tools, "Tools");
  const memory = asSubsystem(parsed.memory, "Memory");
  const perspicacite = asSubsystem(parsed.perspicacite, "Perspicacite");
  const cluster = asSubsystem(parsed.cluster, "Cluster");
  const checkedAt =
    typeof parsed.checkedAt === "string" && parsed.checkedAt
      ? parsed.checkedAt
      : new Date().toISOString();

  // `na` means the project's MCP server is missing, not "fine". `disabled`
  // is an explicit user choice and stays ok.
  const bad = (state: HealthState): boolean => state === "down" || state === "na";
  return {
    ok: !bad(tools.state) && !bad(memory.state),
    checkedAt,
    workspaceMode: workspace.workspaceMode,
    workspaceLabel: workspace.workspaceLabel,
    tools,
    memory,
    perspicacite,
    cluster,
    detail: `tools=${tools.state} memory=${memory.state} perspicacite=${perspicacite.state} cluster=${cluster.state}`,
  };
}
