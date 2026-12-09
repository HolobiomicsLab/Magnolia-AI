import { buildTargetCommand, type BridgeTarget, type CommandSpec } from "./bridge.js";

/** The model choices persisted in <repo>/opencode_cc_mem/.magnolia/llm-setup.json. */
export interface ModelSettings {
  readonly mainModel: string;
  readonly memoryModel: string;
  readonly memoryProvider: string;
  readonly memoryEnabled: boolean;
  readonly path: string;
}

export interface GetModelSettingsResult {
  readonly ok: boolean;
  readonly settings: ModelSettings;
  readonly message: string;
}

export interface SetModelSettingsResult {
  readonly ok: boolean;
  readonly verified: boolean;
  readonly settings: ModelSettings;
  readonly message: string;
}

export interface VerifyModelSettingResult {
  readonly ok: boolean;
  readonly message: string;
}

// Reads, validates and atomically writes the model side file. The renderer
// never touches the file: the host runs this through buildTargetCommand, so
// local, WSL and SSH targets behave the same. "verify" makes one real call
// with the memory client and only then enables memory.
export const MODEL_SETTINGS_PY = [
  "import json, os, pathlib, sys, tempfile",
  "",
  "repo = pathlib.Path(sys.argv[2])",
  "mode = sys.argv[3]",
  "payload = json.loads(sys.argv[4]) if len(sys.argv) > 4 and sys.argv[4] else {}",
  "side = repo / 'opencode_cc_mem' / '.magnolia' / 'llm-setup.json'",
  "",
  "def _load():",
  "    try:",
  "        data = json.loads(side.read_text(encoding='utf-8'))",
  "        return data if isinstance(data, dict) else {}",
  "    except Exception:",
  "        return {}",
  "",
  "def _settings(data):",
  "    return {",
  "        'mainModel': str(data.get('main_model') or ''),",
  "        'memoryModel': str(data.get('memory_model') or ''),",
  "        'memoryProvider': str(data.get('memory_provider') or ''),",
  "        'memoryEnabled': data.get('memory_enabled') is True,",
  "        'path': str(side),",
  "    }",
  "",
  "def _valid(value):",
  "    if not isinstance(value, str):",
  "        return False",
  "    if not value or len(value) > 120:",
  "        return False",
  "    if any(ord(c) < 32 for c in value):",
  "        return False",
  "    allowed = '._:/-'",
  "    return all(c.isalnum() or c in allowed for c in value)",
  "",
  "def _load_env_file():",
  "    path = pathlib.Path(os.environ.get('MAGNOLIA_ENV_FILE') or str(pathlib.Path.home() / '.config' / 'magnolia' / 'env'))",
  "    loaded = {}",
  "    try:",
  "        for raw in path.read_text(encoding='utf-8').splitlines():",
  "            line = raw.strip()",
  "            if not line or line.startswith('#'):",
  "                continue",
  "            if line.startswith('export '):",
  "                line = line[7:].strip()",
  "            if '=' not in line:",
  "                continue",
  "            key, value = line.split('=', 1)",
  "            key = key.strip()",
  "            value = value.strip().strip(chr(34)).strip(chr(39))",
  "            if key:",
  "                loaded[key] = value",
  "    except Exception:",
  "        pass",
  "    return loaded",
  "",
  "def _probe(model, provider):",
  "    env = os.environ.copy()",
  "    for key, value in _load_env_file().items():",
  "        if not env.get(key):",
  "            env[key] = value",
  "    env['MAGNOLIA_MEMORY_MODEL'] = model",
  "    if provider:",
  "        env['MAGNOLIA_MEMORY_PROVIDER'] = provider",
  "    else:",
  "        env.pop('MAGNOLIA_MEMORY_PROVIDER', None)",
  "    for candidate in (env.get('MAGNOLIA_OPENCODE_V2_BIN') or '',",
  "                      str(pathlib.Path.home() / '.local' / 'share' / 'magnolia-v2' / 'bin' / 'opencode')):",
  "        if candidate and pathlib.Path(candidate).is_file():",
  "            env['MAGNOLIA_OPENCODE_BIN'] = candidate",
  "            break",
  "    sys.path.insert(0, str(repo / 'opencode_cc_mem' / 'mcp-servers' / 'compchem-memory' / 'src'))",
  "    os.environ.clear()",
  "    os.environ.update(env)",
  "    try:",
  "        from compchem_memory.llm import call_llm, _resolve_call",
  "        resolved_provider, resolved_model = _resolve_call()",
  "        if not resolved_provider:",
  "            return False, 'no provider: add an API key or sign in to OpenCode'",
  "        out = call_llm('You are a connectivity probe. Reply with exactly: MEMORY_OK',",
  "                       'ping', max_tokens=200, temperature=0, disable_thinking=True)",
  "        if out and 'MEMORY_OK' in out:",
  "            return True, 'verified ' + str(resolved_model) + ' via ' + str(resolved_provider)",
  "        return False, 'probe returned no MEMORY_OK (' + str(resolved_provider) + ')'",
  "    except Exception as exc:",
  "        return False, str(exc)[:300]",
  "",
  "def _write(data):",
  "    side.parent.mkdir(parents=True, exist_ok=True)",
  "    fd, tmp = tempfile.mkstemp(dir=str(side.parent), prefix='.llm-setup.', suffix='.tmp')",
  "    try:",
  "        with os.fdopen(fd, 'w', encoding='utf-8') as fh:",
  "            json.dump(data, fh, indent=2, sort_keys=True)",
  "            fh.write(chr(10))",
  "            fh.flush()",
  "            os.fsync(fh.fileno())",
  "        os.chmod(tmp, 0o600)",
  "        os.replace(tmp, side)",
  "        return None",
  "    except Exception as exc:",
  "        try:",
  "            os.unlink(tmp)",
  "        except OSError:",
  "            pass",
  "        return str(exc)",
  "",
  "if mode == 'get':",
  "    print(json.dumps({'ok': True, 'settings': _settings(_load()), 'message': ''}))",
  "    raise SystemExit(0)",
  "",
  "if mode == 'verify':",
  "    model = str(payload.get('model') or '').strip()",
  "    provider = str(payload.get('provider') or '').strip()",
  "    if not _valid(model) or (provider and not _valid(provider)):",
  "        print(json.dumps({'ok': False, 'message': 'invalid model or provider string'}))",
  "        raise SystemExit(0)",
  "    ok, msg = _probe(model, provider)",
  "    print(json.dumps({'ok': ok, 'message': msg}))",
  "    raise SystemExit(0)",
  "",
  "if mode == 'keyenv':",
  "    key = str(payload.get('key') or '')",
  "    env = os.environ.copy()",
  "    for k, v in _load_env_file().items():",
  "        if not env.get(k):",
  "            env[k] = v",
  "    print(json.dumps({'ok': bool(key and env.get(key)), 'message': ''}))",
  "    raise SystemExit(0)",
  "",
  "if mode == 'set':",
  "    orig = _load()",
  "    data = dict(orig)",
  "    before_memory = (str(data.get('memory_model') or ''), str(data.get('memory_provider') or ''))",
  "    for key, field in (('mainModel', 'main_model'), ('memoryModel', 'memory_model'), ('memoryProvider', 'memory_provider')):",
  "        if key in payload and payload[key] is not None:",
  "            value = str(payload[key]).strip()",
  "            if key == 'memoryProvider' and value == '':",
  "                data[field] = ''",
  "                continue",
  "            if not _valid(value):",
  "                print(json.dumps({'ok': False, 'verified': False, 'settings': _settings(orig), 'message': 'invalid ' + key}))",
  "                raise SystemExit(0)",
  "            data[field] = value",
  "    after_memory = (str(data.get('memory_model') or ''), str(data.get('memory_provider') or ''))",
  "    verify = bool(payload.get('verify'))",
  "    verified = False",
  "    message = 'saved'",
  "    if verify:",
  "        if not data.get('memory_model'):",
  "            print(json.dumps({'ok': False, 'verified': False, 'settings': _settings(orig), 'message': 'no memory model to verify'}))",
  "            raise SystemExit(0)",
  "        verified, message = _probe(str(data['memory_model']), str(data.get('memory_provider') or ''))",
  "        if not verified:",
  "            print(json.dumps({'ok': False, 'verified': False, 'settings': _settings(orig), 'message': message}))",
  "            raise SystemExit(0)",
  "        data['memory_enabled'] = True",
  "    elif after_memory != before_memory:",
  "        data['memory_enabled'] = False",
  "    err = _write(data)",
  "    if err:",
  "        print(json.dumps({'ok': False, 'verified': verified, 'settings': _settings(orig), 'message': 'write failed: ' + err}))",
  "        raise SystemExit(0)",
  "    print(json.dumps({'ok': True, 'verified': verified, 'settings': _settings(data), 'message': message}))",
  "    raise SystemExit(0)",
  "",
  "print(json.dumps({'ok': False, 'message': 'unknown mode'}))",
].join("\n");

export function buildGetModelSettingsSpec(target: BridgeTarget): CommandSpec {
  return buildTargetCommand(
    target,
    [target.pythonBin, "-", "settings", target.repoRoot, "get", ""],
    { requirePty: false, stdinText: MODEL_SETTINGS_PY },
  );
}

export function buildSetModelSettingsSpec(
  target: BridgeTarget,
  params: {
    readonly mainModel?: string;
    readonly memoryModel?: string;
    readonly memoryProvider?: string;
    readonly verify: boolean;
  },
): CommandSpec {
  const payload = JSON.stringify({
    mainModel: params.mainModel ?? null,
    memoryModel: params.memoryModel ?? null,
    memoryProvider: params.memoryProvider ?? null,
    verify: params.verify,
  });
  return buildTargetCommand(
    target,
    [target.pythonBin, "-", "settings", target.repoRoot, "set", payload],
    { requirePty: false, stdinText: MODEL_SETTINGS_PY },
  );
}

export function buildVerifyModelSettingSpec(
  target: BridgeTarget,
  params: { readonly model: string; readonly provider?: string },
): CommandSpec {
  const payload = JSON.stringify({ model: params.model, provider: params.provider ?? "" });
  return buildTargetCommand(
    target,
    [target.pythonBin, "-", "settings", target.repoRoot, "verify", payload],
    { requirePty: false, stdinText: MODEL_SETTINGS_PY },
  );
}
