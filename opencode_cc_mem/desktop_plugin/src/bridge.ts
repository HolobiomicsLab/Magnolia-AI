export type BridgeMode = "local" | "wsl" | "ssh";
export type ConfiguredMode = "auto" | BridgeMode;

export interface BridgeTarget {
  readonly mode: BridgeMode;
  readonly repoRoot: string;
  readonly pythonBin: string;
  readonly wslDistro?: string;
  readonly sshHost?: string;
}

export interface CommandSpec {
  readonly command: string;
  readonly args: string[];
  readonly cwd?: string;
  readonly env?: Readonly<Record<string, string>>;
  readonly stdinText?: string;
  readonly usedPty: boolean;
}

export interface RunCommandOptions {
  readonly timeoutMs?: number;
  readonly maxBufferBytes?: number;
  readonly signal?: AbortSignal;
}

export interface ExecResult {
  readonly exitCode: number;
  readonly stdout: string;
  readonly stderr: string;
  readonly usedPty: boolean;
  readonly commandPreview: string;
}

const DEFAULT_TIMEOUT_MS = 15_000;
const DEFAULT_MAX_BUFFER_BYTES = 4 * 1024 * 1024;
const KILL_GRACE_MS = 250;

// Stdin-only PTY wrapper executed inside the target environment (local, wsl --exec,
// or ssh -T). Allocating a PTY solely for child `stdin` satisfies `front._require_terminal()`
// (`sys.stdin.isatty() == True`) while keeping `stdout` (JSON) and `stderr` as separate
// unmangled pipes with zero `\r\n` translation and zero grandchild slave-fd hangs.
const PTY_RUNNER_PY = [
  "import os, pty, subprocess, sys",
  "m, s = pty.openpty()",
  "try:",
  "    try:",
  "        p = subprocess.Popen(sys.argv[2:], stdin=s)",
  "    except OSError as e:",
  "        print(e, file=sys.stderr)",
  "        raise SystemExit(127)",
  "    os.close(s); s = -1",
  "    rc = p.wait()",
  "    raise SystemExit(128 - rc if rc < 0 else rc)",
  "finally:",
  "    if s >= 0: os.close(s)",
  "    os.close(m)",
].join("\n");

// Pure ASCII base64 + quote/newline-free `-c` bootstrap so Windows `CreateProcessW`
// -> `wsl.exe --exec` marshalling never encounters `\n` or nested quotes, and
// renderer evaluation never touches Node's global `Buffer`.
const PTY_RUNNER_B64 = btoa(PTY_RUNNER_PY);
const PTY_BOOTSTRAP_EXPR = "import base64,sys;exec(base64.b64decode(sys.argv[1]))";

function containsNulOrControl(value: string): boolean {
  return value.includes("\0") || value.includes("\r") || value.includes("\n");
}

function validateSafeToken(value: string, label: string): string {
  const trimmed = value.trim();
  if (!trimmed) {
    throw new Error(`${label} must not be empty`);
  }
  if (trimmed.startsWith("-")) {
    throw new Error(`${label} must not start with '-'`);
  }
  if (/\s/.test(trimmed) || containsNulOrControl(trimmed)) {
    throw new Error(`${label} must not contain whitespace or control characters`);
  }
  return trimmed;
}

function assertNoNul(value: string, label: string): string {
  if (value.includes("\0")) {
    throw new Error(`${label} must not contain NUL bytes`);
  }
  return value;
}

function assertNonEmptyClean(value: string, label: string): string {
  if (!value) {
    throw new Error(`${label} must not be empty`);
  }
  return assertNoNul(value, label);
}

function isLoopbackHostname(rawHostname: string): boolean {
  const host = rawHostname.toLowerCase().replace(/^\[|\]$/g, "");
  return (
    host === "localhost" ||
    host === "localhost." ||
    host === "::1" ||
    host === "0:0:0:0:0:0:0:1" ||
    host === "::ffff:127.0.0.1" ||
    /^127(?:\.\d{1,3}){3}$/.test(host)
  );
}

export function isLoopbackServerUrl(serverUrl: string): boolean {
  const trimmed = serverUrl.trim();
  if (!trimmed) {
    return true;
  }
  try {
    const parsed = new URL(trimmed);
    return isLoopbackHostname(parsed.hostname);
  } catch {
    return false;
  }
}

export function resolveEndpointMode(
  platform: NodeJS.Platform,
  sameMachine: boolean,
  configured: ConfiguredMode = "auto",
  serverUrl = "",
): BridgeMode {
  if (configured !== "auto") {
    return configured;
  }
  if (platform === "win32") {
    return isLoopbackServerUrl(serverUrl) ? "wsl" : "ssh";
  }
  return sameMachine ? "local" : "ssh";
}

function shellQuote(arg: string): string {
  return `'${arg.replace(/'/g, `'\\''`)}'`;
}

function wrapWithPty(pythonBin: string, innerArgv: readonly string[]): string[] {
  return [pythonBin, "-c", PTY_BOOTSTRAP_EXPR, PTY_RUNNER_B64, ...innerArgv];
}

export function buildTargetCommand(
  target: BridgeTarget,
  innerArgv: readonly string[],
  options: { readonly requirePty?: boolean; readonly stdinText?: string } = {},
): CommandSpec {
  if (innerArgv.length === 0) {
    throw new Error("innerArgv must contain at least an executable");
  }
  const rawRepoRoot = target.repoRoot.trim();
  const rawPythonBin = target.pythonBin.trim();
  const repoRoot = assertNonEmptyClean(rawRepoRoot, "repoRoot");
  if (containsNulOrControl(repoRoot)) {
    throw new Error("repoRoot must not contain NUL or newline characters");
  }
  const pythonBin = assertNonEmptyClean(rawPythonBin, "pythonBin");
  if (containsNulOrControl(pythonBin) || pythonBin.startsWith("-")) {
    throw new Error("pythonBin must not start with '-' or contain control characters");
  }
  assertNonEmptyClean(innerArgv[0], "innerArgv[0]");
  for (let i = 1; i < innerArgv.length; i += 1) {
    assertNoNul(innerArgv[i], `innerArgv[${i}]`);
  }

  const requirePty = Boolean(options.requirePty);
  if (requirePty && options.stdinText !== undefined) {
    throw new Error("Cannot combine requirePty with stdinText");
  }
  const stdinProps =
    options.stdinText !== undefined ? { stdinText: options.stdinText } : {};
  const codeRoot = `${repoRoot.replace(/\/+$/, "")}/opencode_cc_mem`;
  const effectiveArgv = requirePty ? wrapWithPty(pythonBin, innerArgv) : [...innerArgv];

  if (target.mode === "local") {
    return {
      command: effectiveArgv[0],
      args: effectiveArgv.slice(1),
      cwd: codeRoot,
      ...stdinProps,
      usedPty: requirePty,
    };
  }

  if (target.mode === "wsl") {
    const wslArgs: string[] = [];
    if (target.wslDistro !== undefined && target.wslDistro.trim() !== "") {
      wslArgs.push("-d", validateSafeToken(target.wslDistro, "wslDistro"));
    }
    // `--exec` passes argv directly to execvp inside WSL without invoking the user's shell.
    wslArgs.push("--cd", codeRoot, "--exec", ...effectiveArgv);
    return {
      command: "wsl.exe",
      args: wslArgs,
      ...stdinProps,
      usedPty: requirePty,
    };
  }

  if (!target.sshHost || !target.sshHost.trim()) {
    throw new Error("ssh mode requires options.sshHost to be configured");
  }
  const sshHost = validateSafeToken(target.sshHost, "sshHost");
  const remoteCmd = `cd ${shellQuote(codeRoot)} && ${effectiveArgv.map(shellQuote).join(" ")}`;
  return {
    command: "ssh",
    args: [
      "-T",
      "-o",
      "BatchMode=yes",
      "-o",
      "ConnectTimeout=10",
      "-o",
      "LogLevel=ERROR",
      "--",
      sshHost,
      remoteCmd,
    ],
    ...stdinProps,
    usedPty: requirePty,
  };
}

export function buildFrontCommand(
  target: BridgeTarget,
  frontArgs: readonly string[],
  options: { readonly requirePty?: boolean } = {},
): CommandSpec {
  return buildTargetCommand(
    target,
    [target.pythonBin, "-m", "router_runner.front", ...frontArgs],
    options,
  );
}

const QUOTED_PTY_WRAPPER = `${shellQuote("-c")} ${shellQuote(PTY_BOOTSTRAP_EXPR)} ${shellQuote(PTY_RUNNER_B64)}`;

function redactRemoteCommand(remoteCmd: string): string {
  return remoteCmd
    .replace(QUOTED_PTY_WRAPPER, "<pty-wrapper>")
    .replace(/'--nonce'\s+'(?:[^'\\]|\\')*'/g, "'--nonce' '<redacted>'")
    .replace(/'--nonce=(?:[^'\\]|\\')*'/g, "'--nonce=<redacted>'");
}

export function formatCommandPreview(spec: CommandSpec): string {
  if (spec.command === "ssh" && spec.args.length > 0) {
    const sshSanitized = [
      ...spec.args.slice(0, -1),
      redactRemoteCommand(spec.args[spec.args.length - 1]),
    ];
    const sshHead = [spec.command, ...sshSanitized];
    return sshHead.length > 14 ? `${sshHead.slice(0, 14).join(" ")} ...` : sshHead.join(" ");
  }

  const sanitized: string[] = [];
  let skipNextAsSecret = false;

  for (let i = 0; i < spec.args.length; i += 1) {
    const arg = spec.args[i];
    if (skipNextAsSecret) {
      sanitized.push("<redacted>");
      skipNextAsSecret = false;
      continue;
    }
    if (arg === "--nonce") {
      sanitized.push(arg);
      skipNextAsSecret = true;
      continue;
    }
    if (arg.startsWith("--nonce=")) {
      sanitized.push("--nonce=<redacted>");
      continue;
    }
    if (
      arg === "-c" &&
      spec.args[i + 1] === PTY_BOOTSTRAP_EXPR &&
      spec.args[i + 2] === PTY_RUNNER_B64
    ) {
      sanitized.push("<pty-wrapper>");
      i += 2;
      continue;
    }
    sanitized.push(arg);
  }

  const head = [spec.command, ...sanitized];
  return head.length > 14 ? `${head.slice(0, 14).join(" ")} ...` : head.join(" ");
}

function killChildTree(pid: number | undefined, signal: NodeJS.Signals): void {
  if (!pid) return;
  if (process.platform !== "win32") {
    try {
      process.kill(-pid, signal);
      return;
    } catch {
      // Fallback to direct child signal if process group no longer exists.
    }
  }
  try {
    process.kill(pid, signal);
  } catch {
    // Process already exited.
  }
}

export async function runCommandSpec(
  spec: CommandSpec,
  optionsOrTimeout: number | RunCommandOptions = DEFAULT_TIMEOUT_MS,
): Promise<ExecResult> {
  const opts: RunCommandOptions =
    typeof optionsOrTimeout === "number"
      ? { timeoutMs: optionsOrTimeout }
      : optionsOrTimeout;
  const timeoutMs = opts.timeoutMs ?? DEFAULT_TIMEOUT_MS;
  const maxBufferBytes = opts.maxBufferBytes ?? DEFAULT_MAX_BUFFER_BYTES;
  const signal = opts.signal;
  const commandPreview = formatCommandPreview(spec);

  if (spec.command.includes("\0") || spec.args.some((a) => a.includes("\0"))) {
    return {
      exitCode: 127,
      stdout: "",
      stderr: "Invalid command specification: NUL byte in arguments",
      usedPty: spec.usedPty,
      commandPreview,
    };
  }

  if (signal?.aborted) {
    return {
      exitCode: 130,
      stdout: "",
      stderr: "Command aborted before start",
      usedPty: spec.usedPty,
      commandPreview,
    };
  }

  // Dynamic import keeps `node:child_process` out of renderer-window top-level evaluation.
  const { spawn } = await import("node:child_process");

  return await new Promise<ExecResult>((resolve) => {
    let child: ReturnType<typeof spawn>;
    try {
      child = spawn(spec.command, spec.args, {
        cwd: spec.cwd,
        env: spec.env ? { ...process.env, ...spec.env } : process.env,
        stdio: [spec.stdinText !== undefined ? "pipe" : "ignore", "pipe", "pipe"],
        detached: process.platform !== "win32",
        windowsHide: true,
      });
      if (spec.stdinText !== undefined && child.stdin) {
        child.stdin.on("error", () => {
          // Process exited or closed stdin early; close/error events report outcome.
        });
        child.stdin.end(spec.stdinText, "utf8");
      }
    } catch (err) {
      resolve({
        exitCode: 127,
        stdout: "",
        stderr: err instanceof Error ? err.message : String(err),
        usedPty: spec.usedPty,
        commandPreview,
      });
      return;
    }

    const stdoutChunks: Buffer[] = [];
    const stderrChunks: Buffer[] = [];
    let totalBytes = 0;
    let settled = false;
    let terminating = false;
    let forcedExitCode: number | null = null;
    let forcedNote = "";
    let graceTimer: ReturnType<typeof setTimeout> | undefined;

    const cleanup = () => {
      clearTimeout(timeoutTimer);
      if (graceTimer) clearTimeout(graceTimer);
      signal?.removeEventListener("abort", onAbort);
    };

    const finish = (code: number) => {
      if (settled) return;
      settled = true;
      cleanup();
      const stdout = Buffer.concat(stdoutChunks).toString("utf8");
      const rawStderr = Buffer.concat(stderrChunks).toString("utf8");
      const stderr = forcedNote
        ? [rawStderr.trimEnd(), forcedNote].filter(Boolean).join("\n")
        : rawStderr;
      resolve({
        exitCode: forcedExitCode ?? code,
        stdout,
        stderr,
        usedPty: spec.usedPty,
        commandPreview,
      });
    };

    const terminate = (code: number, note: string) => {
      if (settled || terminating) return;
      terminating = true;
      forcedExitCode = code;
      forcedNote = note;
      clearTimeout(timeoutTimer);
      killChildTree(child.pid, "SIGTERM");
      graceTimer = setTimeout(() => {
        killChildTree(child.pid, "SIGKILL");
        finish(code);
      }, KILL_GRACE_MS);
    };

    const timeoutTimer = setTimeout(() => {
      terminate(124, `Command timed out after ${timeoutMs}ms`);
    }, timeoutMs);

    const onAbort = () => {
      terminate(130, "Command aborted");
    };
    signal?.addEventListener("abort", onAbort, { once: true });

    const appendChunk = (target: Buffer[], chunk: Buffer) => {
      if (settled || terminating) return;
      if (totalBytes + chunk.length > maxBufferBytes) {
        const remaining = Math.max(0, maxBufferBytes - totalBytes);
        if (remaining > 0) {
          target.push(chunk.subarray(0, remaining));
          totalBytes += remaining;
        }
        terminate(137, `Command output exceeded ${maxBufferBytes} bytes`);
        return;
      }
      totalBytes += chunk.length;
      target.push(chunk);
    };

    child.stdout?.on("data", (chunk: Buffer) => appendChunk(stdoutChunks, chunk));
    child.stderr?.on("data", (chunk: Buffer) => appendChunk(stderrChunks, chunk));

    child.on("error", (err) => {
      if (!forcedNote) {
        forcedNote = err.message;
      }
      finish(127);
    });

    child.on("close", (code, termSignal) => {
      if (code !== null) {
        finish(code);
        return;
      }
      finish(termSignal ? 128 : 1);
    });
  });
}
