import { test as base, expect, type BrowserContext } from "@playwright/test";
import { spawn, spawnSync, type ChildProcess } from "node:child_process";
import crypto from "node:crypto";
import { once } from "node:events";
import fs from "node:fs";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const REPO_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const TEMP_PREFIX = "chavanni-e2e-";
const OWNER_MARKER = ".chavanni-e2e-owner";
const BUILD_INDEX = path.join(REPO_ROOT, "src/chavanni/web/static/index.html");
const ENV_FOLDERS = {
  CHAVANNI_DATA_DIR: "data",
  CHAVANNI_CONFIG_DIR: "config",
  HOME: "home",
  XDG_DATA_HOME: "xdg-data",
  XDG_CONFIG_HOME: "xdg-config",
} as const;

export interface TempEnvironment {
  root: string;
  marker: string;
  env: NodeJS.ProcessEnv;
}

function assertOwnedTempEnvironment(temp: TempEnvironment): void {
  const realTmp = fs.realpathSync(os.tmpdir());
  const realRoot = fs.realpathSync(temp.root);
  if (
    path.dirname(realRoot) !== realTmp ||
    !path.basename(realRoot).startsWith(TEMP_PREFIX)
  ) {
    throw new Error(`Refusing to use ${temp.root}: not a temporary folder this test made.`);
  }
  const markerPath = path.join(realRoot, OWNER_MARKER);
  if (!fs.existsSync(markerPath) || fs.readFileSync(markerPath, "utf8") !== temp.marker) {
    throw new Error(`Refusing to use ${temp.root}: missing or wrong ownership marker.`);
  }
  for (const [key, folder] of Object.entries(ENV_FOLDERS)) {
    const value = temp.env[key];
    if (!value) throw new Error(`Refusing to start: ${key} is not set to a test folder.`);
    const resolved = fs.realpathSync(path.resolve(value));
    const expected = path.join(realRoot, folder);
    if (resolved !== expected) {
      throw new Error(
        `Refusing to start: ${key}=${value} is not the temporary folder ${expected} this test made.`
      );
    }
  }
}

function createTempEnvironment(): TempEnvironment {
  const realTmp = fs.realpathSync(os.tmpdir());
  const root = fs.realpathSync(fs.mkdtempSync(path.join(realTmp, TEMP_PREFIX)));
  const marker = crypto.randomUUID();
  fs.writeFileSync(path.join(root, OWNER_MARKER), marker, { mode: 0o600 });
  const folders = Object.fromEntries(
    Object.entries(ENV_FOLDERS).map(([key, folder]) => [key, path.join(root, folder)])
  ) as Record<keyof typeof ENV_FOLDERS, string>;
  for (const folder of Object.values(folders)) fs.mkdirSync(folder, { mode: 0o700 });
  const baseEnv: NodeJS.ProcessEnv = { ...process.env };
  // A developer's environment must not leak a real data/config folder or host override into a test.
  for (const key of Object.keys(baseEnv)) {
    if (key.startsWith("CHAVANNI_")) delete baseEnv[key];
  }
  const temp: TempEnvironment = {
    root,
    marker,
    // The local test server speaks http://localhost; a Secure-only cookie is not needed for it.
    env: { ...baseEnv, ...folders, CHAVANNI_COOKIE_SECURE: "0" },
  };
  assertOwnedTempEnvironment(temp);
  return temp;
}

function removeTempEnvironment(temp: TempEnvironment): void {
  // Check again immediately before removing anything; this only ever deletes the folder made above.
  assertOwnedTempEnvironment(temp);
  fs.rmSync(temp.root, { recursive: true, force: true });
}

function chavanniCommand(args: string[]): { command: string; args: string[] } {
  const venvBin = path.join(REPO_ROOT, ".venv", "bin", "chavanni");
  if (fs.existsSync(venvBin)) return { command: venvBin, args };
  return { command: "uv", args: ["run", "chavanni", ...args] };
}

export class AppServer {
  readonly url: string;
  readonly temp: TempEnvironment;
  private process: ChildProcess | null = null;
  private logs = "";

  constructor(temp: TempEnvironment, url: string) {
    this.temp = temp;
    this.url = url;
  }

  attach(proc: ChildProcess): void {
    this.process = proc;
    const collect = (chunk: Buffer) => {
      this.logs += chunk.toString("utf8");
      if (this.logs.length > 40_000) this.logs = this.logs.slice(-40_000);
    };
    proc.stdout?.on("data", collect);
    proc.stderr?.on("data", collect);
  }

  runCli(args: string[]): string {
    assertOwnedTempEnvironment(this.temp);
    const { command, args: argv } = chavanniCommand(args);
    const result = spawnSync(command, argv, {
      cwd: REPO_ROOT,
      env: this.temp.env,
      encoding: "utf8",
      timeout: 60_000,
    });
    if (result.status !== 0) {
      throw new Error(
        `chavanni ${args.join(" ")} failed (${result.status}):\n${result.stdout}\n${result.stderr}`
      );
    }
    return result.stdout.trim();
  }

  createSession(): string {
    const output = this.runCli(["auth", "create-session"]);
    const lines = output.split(/\r?\n/).filter(Boolean);
    const sid = lines[lines.length - 1]?.trim();
    if (!sid) throw new Error(`No session id in output: ${output}`);
    return sid;
  }

  createBootstrapToken(): string {
    const output = this.runCli(["auth", "bootstrap"]);
    const lines = output
      .split(/\r?\n/)
      .map((line) => line.trim())
      .filter(Boolean);
    const token = lines[lines.length - 1];
    if (!token) throw new Error(`No bootstrap token in output: ${output}`);
    return token;
  }

  get logText(): string {
    return this.logs;
  }

  host(): string {
    return new URL(this.url).host;
  }
}

export async function signInWithCreateSession(
  server: AppServer,
  context: BrowserContext
): Promise<void> {
  const cookieName = "chavanni_session";
  await context.addCookies([
    {
      name: cookieName,
      value: server.createSession(),
      url: server.url,
      httpOnly: true,
      secure: false,
      sameSite: "Strict",
    },
  ]);
  const stored = await context.cookies(server.url);
  if (!stored.some((cookie) => cookie.name === cookieName)) {
    throw new Error("The CLI session cookie was not stored by the browser.");
  }
}

async function freePort(): Promise<number> {
  return new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.once("error", reject);
    srv.listen(0, "127.0.0.1", () => {
      const address = srv.address();
      const port = typeof address === "object" && address ? address.port : 0;
      srv.close(() => resolve(port));
    });
  });
}

async function waitForHealth(server: AppServer, proc: ChildProcess): Promise<void> {
  const deadline = Date.now() + 30_000;
  while (Date.now() < deadline) {
    if (proc.exitCode !== null) {
      throw new Error(`Chavanni web exited before it was ready:\n${server.logText}`);
    }
    try {
      const res = await fetch(`${server.url}/api/health`);
      if (res.ok) return;
    } catch {
      // Server is still starting.
    }
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  throw new Error(`Chavanni web did not become ready at ${server.url}:\n${server.logText}`);
}

async function startServer(): Promise<AppServer> {
  if (!fs.existsSync(BUILD_INDEX)) {
    throw new Error(
      "The frontend is not built. Run `pnpm --dir frontend build` (or `pnpm --dir frontend test:e2e`)."
    );
  }
  const temp = createTempEnvironment();
  const port = await freePort();
  const url = `http://localhost:${port}`;
  const server = new AppServer(temp, url);
  try {
    server.runCli(["migrate", "--yes"]);
    server.runCli(["seed-demo"]);
    assertOwnedTempEnvironment(temp);
    const { command, args } = chavanniCommand([
      "web",
      "--host",
      "127.0.0.1",
      "--port",
      String(port),
    ]);
    const proc = spawn(command, args, {
      cwd: REPO_ROOT,
      env: temp.env,
      stdio: ["ignore", "pipe", "pipe"],
    });
    server.attach(proc);
    await waitForHealth(server, proc);
    return server;
  } catch (err) {
    await stopServer(server);
    removeTempEnvironment(temp);
    throw err;
  }
}

async function waitForExit(proc: ChildProcess, ms: number): Promise<boolean> {
  if (proc.exitCode !== null || proc.signalCode !== null) return true;
  return Promise.race([
    once(proc, "exit").then(() => true),
    new Promise<boolean>((resolve) => setTimeout(() => resolve(false), ms)),
  ]);
}

async function stopServer(server: AppServer): Promise<void> {
  const proc = server.process;
  if (!proc) return;
  if (await waitForExit(proc, 0)) return;
  proc.kill("SIGTERM");
  if (!(await waitForExit(proc, 5_000))) {
    proc.kill("SIGKILL");
    await waitForExit(proc, 5_000);
  }
}

export const test = base.extend<{ appServer: AppServer }>({
  appServer: async ({}, use) => {
    const server = await startServer();
    try {
      await use(server);
    } finally {
      await stopServer(server);
      removeTempEnvironment(server.temp);
    }
  },
});

export { expect };
