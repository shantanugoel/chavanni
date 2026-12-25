#!/usr/bin/env node
/**
 * Build the frontend into a sibling staging folder and swap it into src/chavanni/web/static.
 *
 * Vite's emptyOutDir deletes the target folder before writing new chunks, which breaks concurrent
 * Playwright runs, size checks, or local web servers reading src/chavanni/web/static. Staging on
 * the same filesystem and replacing via two instant renames shrinks the replacement window from
 * several seconds to sub-millisecond, preserves the previous build if Vite fails, and serializes
 * concurrent swaps with an ownership-checked lock directory that fails closed on stale locks
 * (never evicting another live builder's lock).
 */
import { spawnSync } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const FRONTEND_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
// Fixed publication target; CHAVANNI_STATIC_OUT_DIR is only set on the child Vite process so an
// inherited env var can never cause this wrapper to replace or delete an unrelated directory.
const TARGET_DIR = path.resolve(FRONTEND_DIR, "../src/chavanni/web/static");
const PARENT_DIR = path.dirname(TARGET_DIR);
const LOCK_DIR = path.join(PARENT_DIR, ".static-swap.lock");
const LOCK_OWNER = path.join(LOCK_DIR, "owner");
const LOCK_TIMEOUT_MS = 30_000;
const STALE_CONFIRM_MS = 500;

function pidAlive(pid) {
  if (!Number.isInteger(pid) || pid <= 0) return false;
  try {
    process.kill(pid, 0);
    return true;
  } catch (err) {
    return err?.code === "EPERM";
  }
}

function sleepSync(ms) {
  const buf = new Int32Array(new SharedArrayBuffer(4));
  Atomics.wait(buf, 0, 0, ms);
}

function parseOwner(ownerPath) {
  try {
    const raw = fs.readFileSync(ownerPath, "utf8").trim();
    const [pidText, token] = raw.split(":");
    const pid = Number.parseInt(pidText, 10);
    if (!Number.isInteger(pid) || !token) return null;
    return { pid, token, raw };
  } catch {
    return null;
  }
}

function acquireLock(myOwner, suffix) {
  const deadline = Date.now() + LOCK_TIMEOUT_MS;
  let deadSeenRaw = null;
  let deadSeenAt = 0;

  while (true) {
    try {
      fs.mkdirSync(LOCK_DIR);
      const tmpOwner = path.join(LOCK_DIR, `.owner-${suffix}`);
      fs.writeFileSync(tmpOwner, `${myOwner}\n`, "utf8");
      fs.renameSync(tmpOwner, LOCK_OWNER);
      return;
    } catch (err) {
      if (err?.code !== "EEXIST") throw err;
    }

    // Fail closed if a dead PID holds the lock unchanged past the brief owner-write grace window.
    // Never unlink or rename another process's lock directory: doing so without kernel flock can
    // race a freshly acquired live lock and let two builders into the swap section simultaneously.
    const owner = parseOwner(LOCK_OWNER);
    if (owner && !pidAlive(owner.pid)) {
      if (deadSeenRaw === owner.raw) {
        if (Date.now() - deadSeenAt >= STALE_CONFIRM_MS) {
          throw new Error(
            `Frontend build swap lock ${LOCK_DIR} is held by dead PID ${owner.pid}. ` +
              `Remove ${LOCK_DIR} and retry.`
          );
        }
      } else {
        deadSeenRaw = owner.raw;
        deadSeenAt = Date.now();
      }
    } else {
      deadSeenRaw = null;
      deadSeenAt = 0;
    }

    if (Date.now() >= deadline) {
      const holder = owner ? ` (held by PID ${owner.pid})` : "";
      throw new Error(`Timed out waiting for frontend build swap lock at ${LOCK_DIR}${holder}`);
    }
    sleepSync(25);
  }
}

function releaseLock(myOwner, suffix) {
  const current = parseOwner(LOCK_OWNER);
  if (!current || current.raw !== myOwner) return;
  const releaseDir = path.join(PARENT_DIR, `.static-release-${suffix}`);
  try {
    fs.renameSync(LOCK_DIR, releaseDir);
  } catch {
    return;
  }
  fs.rmSync(releaseDir, { recursive: true, force: true });
}

function main() {
  fs.mkdirSync(PARENT_DIR, { recursive: true });

  const suffix = `${process.pid}-${crypto.randomBytes(4).toString("hex")}`;
  const myOwner = `${process.pid}:${crypto.randomBytes(8).toString("hex")}`;
  const stageDir = path.join(PARENT_DIR, `.static-stage-${suffix}`);
  const backupDir = path.join(PARENT_DIR, `.static-old-${suffix}`);
  const viteBin = path.resolve(FRONTEND_DIR, "node_modules/vite/bin/vite.js");

  if (!fs.existsSync(viteBin)) {
    console.error(
      "ERROR: frontend dependencies are not installed (missing vite). Run: ./scripts/worktree.sh bootstrap"
    );
    process.exitCode = 1;
    return;
  }

  let swapped = false;
  let preserveBackup = false;
  try {
    const res = spawnSync(process.execPath, [viteBin, "build", ...process.argv.slice(2)], {
      cwd: FRONTEND_DIR,
      stdio: "inherit",
      env: { ...process.env, CHAVANNI_STATIC_OUT_DIR: stageDir },
    });
    if (res.error) throw res.error;
    if (res.status !== 0) {
      process.exitCode = res.status ?? 1;
      return;
    }

    acquireLock(myOwner, suffix);
    try {
      const hadTarget = fs.existsSync(TARGET_DIR);
      if (hadTarget) {
        fs.renameSync(TARGET_DIR, backupDir);
      }
      try {
        fs.renameSync(stageDir, TARGET_DIR);
        swapped = true;
      } catch (err) {
        if (hadTarget && !fs.existsSync(TARGET_DIR) && fs.existsSync(backupDir)) {
          try {
            fs.renameSync(backupDir, TARGET_DIR);
          } catch (rollbackErr) {
            preserveBackup = true;
            console.error(
              `ERROR: failed to restore previous build at ${TARGET_DIR}; backup kept at ${backupDir}:`,
              rollbackErr
            );
          }
        }
        throw err;
      }
    } finally {
      releaseLock(myOwner, suffix);
    }
  } finally {
    if (!swapped) {
      fs.rmSync(stageDir, { recursive: true, force: true });
    }
    if (swapped || !preserveBackup) {
      fs.rmSync(backupDir, { recursive: true, force: true });
    }
  }
}

main();
