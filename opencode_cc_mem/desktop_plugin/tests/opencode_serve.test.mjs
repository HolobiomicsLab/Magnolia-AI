import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import {
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  writeFileSync,
} from "node:fs";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import test from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";

const TESTS_DIR = dirname(fileURLToPath(import.meta.url));
const PLUGIN_ROOT = resolve(TESTS_DIR, "..");
const OPENCODE_BIN =
  process.env.OPENCODE_BIN || "/home/tjiang/.local/share/magnolia-v2/bin/opencode";

async function allocateFreePort() {
  return await new Promise((resolvePort, reject) => {
    const server = createServer();
    server.unref();
    server.on("error", reject);
    server.listen(0, "127.0.0.1", () => {
      const addr = server.address();
      if (!addr || typeof addr === "string") {
        server.close(() => reject(new Error("failed to allocate port")));
        return;
      }
      const { port } = addr;
      server.close((err) => (err ? reject(err) : resolvePort(port)));
    });
  });
}

async function waitForPluginActive(
  baseUrl,
  directory,
  authHeader,
  child,
  logs,
  timeoutMs = 15_000,
) {
  const deadline = Date.now() + timeoutMs;
  let lastPayload = null;
  const query = `?directory=${encodeURIComponent(directory)}`;
  while (Date.now() < deadline) {
    if (child.exitCode !== null) {
      throw new Error(
        `opencode serve exited early (${child.exitCode}):\n${logs.join("")}`,
      );
    }
    try {
      const res = await fetch(`${baseUrl}/api/plugin${query}`, {
        headers: { Authorization: authHeader },
      });
      if (res.ok) {
        lastPayload = await res.json();
        const list = Array.isArray(lastPayload?.data) ? lastPayload.data : [];
        const match = list.find(
          (item) =>
            item && typeof item === "object" && item.id === "magnolia.desktop",
        );
        if (match) {
          return { payload: lastPayload, entry: match };
        }
      }
    } catch {
      // Server still booting.
    }
    await new Promise((r) => setTimeout(r, 200));
  }
  throw new Error(
    `Timed out waiting for magnolia.desktop in ${baseUrl}/api/plugin: last=${JSON.stringify(lastPayload)}\n${logs.join("")}`,
  );
}

test("opencode v2.3.0 serve discovers magnolia.desktop via plugins[] and serves ./gui-experimental + options", async (t) => {
  if (!existsSync(OPENCODE_BIN)) {
    const msg = `opencode v2.3.0 binary not found at ${OPENCODE_BIN}`;
    if (process.env.MAGNOLIA_REQUIRE_OPENCODE === "1") {
      assert.fail(msg);
    }
    t.skip(msg);
    return;
  }

  const scratchRoot = mkdtempSync(join(tmpdir(), "magnolia-d0-serve-"));
  const homeDir = join(scratchRoot, "home");
  mkdirSync(homeDir, { recursive: true });
  const configPath = join(scratchRoot, "opencode.json");
  const dbPath = join(scratchRoot, "opencode-test.db");

  const configuredOptions = {
    mode: "wsl",
    repoRoot: "/tmp/magnolia-d0-opt-test",
  };

  writeFileSync(
    configPath,
    JSON.stringify(
      {
        $schema: "https://opencode.ai/config.json",
        plugins: [
          {
            package: pathToFileURL(PLUGIN_ROOT).href,
            options: configuredOptions,
          },
        ],
      },
      null,
      2,
    ),
    "utf8",
  );

  const port = await allocateFreePort();
  const baseUrl = `http://127.0.0.1:${port}`;
  const serverUser = "opencode";
  const serverPass = "magnolia-d0-test-pass";
  const authHeader = `Basic ${Buffer.from(`${serverUser}:${serverPass}`).toString("base64")}`;
  const logs = [];

  const child = spawn(
    OPENCODE_BIN,
    ["serve", "--hostname", "127.0.0.1", "--port", String(port)],
    {
      cwd: scratchRoot,
      env: {
        ...process.env,
        HOME: homeDir,
        XDG_DATA_HOME: join(homeDir, ".local", "share"),
        XDG_STATE_HOME: join(homeDir, ".local", "state"),
        XDG_CACHE_HOME: join(homeDir, ".cache"),
        OPENCODE_TEST_HOME: homeDir,
        OPENCODE_CONFIG: configPath,
        OPENCODE_DB: dbPath,
        OPENCODE_DISABLE_AUTOUPDATE: "1",
        OPENCODE_DISABLE_MODELS_FETCH: "1",
        OPENCODE_DISABLE_PROJECT_CONFIG: "1",
        OPENCODE_SERVER_USERNAME: serverUser,
        OPENCODE_SERVER_PASSWORD: serverPass,
      },
      stdio: ["ignore", "pipe", "pipe"],
    },
  );

  child.stdout.on("data", (chunk) => logs.push(chunk.toString("utf8")));
  child.stderr.on("data", (chunk) => logs.push(chunk.toString("utf8")));

  try {
    const { entry } = await waitForPluginActive(
      baseUrl,
      scratchRoot,
      authHeader,
      child,
      logs,
    );
    assert.equal(entry.id, "magnolia.desktop");
    assert.equal(entry.state?.status, "active");
    assert.deepEqual(entry.features, { server: true, gui: true });

    const guiRes = await fetch(
      `${baseUrl}/api/plugin/gui?id=${encodeURIComponent("magnolia.desktop")}&directory=${encodeURIComponent(scratchRoot)}`,
      { headers: { Authorization: authHeader } },
    );
    assert.equal(guiRes.status, 200);
    const guiPayload = await guiRes.json();
    const expectedBundle = readFileSync(
      resolve(PLUGIN_ROOT, "dist", "gui-experimental.cjs"),
      "utf8",
    );
    assert.equal(guiPayload?.data?.code, expectedBundle);
    assert.deepEqual(guiPayload?.data?.options, configuredOptions);
  } finally {
    if (child.exitCode === null) {
      child.kill("SIGTERM");
      await new Promise((resolveExit) => {
        const timer = setTimeout(() => {
          if (child.exitCode === null) child.kill("SIGKILL");
          resolveExit();
        }, 3000);
        child.once("exit", () => {
          clearTimeout(timer);
          resolveExit();
        });
      });
    }
    rmSync(scratchRoot, { recursive: true, force: true });
  }
});
