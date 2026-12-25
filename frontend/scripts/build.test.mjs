// @vitest-environment node
import { spawn, spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { afterEach, describe, expect, it } from "vitest";

const SCRIPTS_DIR = path.dirname(fileURLToPath(import.meta.url));
const BUILD_SCRIPT = path.join(SCRIPTS_DIR, "build.mjs");

const tempDirs = [];

function makeFakeRepo(viteBody, existingHtml) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "chavanni-build-test-"));
  tempDirs.push(root);
  const fe = path.join(root, "frontend");
  const scriptsDir = path.join(fe, "scripts");
  const viteDir = path.join(fe, "node_modules", "vite", "bin");
  const webDir = path.join(root, "src", "chavanni", "web");
  const staticDir = path.join(webDir, "static");

  fs.mkdirSync(scriptsDir, { recursive: true });
  fs.mkdirSync(viteDir, { recursive: true });
  fs.mkdirSync(webDir, { recursive: true });
  fs.copyFileSync(BUILD_SCRIPT, path.join(scriptsDir, "build.mjs"));
  fs.writeFileSync(path.join(fe, "package.json"), '{"type": "module"}\n', "utf8");
  fs.writeFileSync(path.join(viteDir, "vite.js"), viteBody, "utf8");
  if (existingHtml !== undefined) {
    fs.mkdirSync(staticDir, { recursive: true });
    fs.writeFileSync(path.join(staticDir, "index.html"), existingHtml, "utf8");
  }
  return { root, fe, webDir, staticDir, script: path.join(scriptsDir, "build.mjs") };
}

afterEach(() => {
  while (tempDirs.length > 0) {
    const dir = tempDirs.pop();
    if (dir) fs.rmSync(dir, { recursive: true, force: true });
  }
});

describe("frontend/scripts/build.mjs", () => {
  it("preserves the existing static build and cleans up staging when Vite fails", () => {
    const repo = makeFakeRepo(
      [
        'import fs from "node:fs";',
        "fs.mkdirSync(process.env.CHAVANNI_STATIC_OUT_DIR, { recursive: true });",
        'fs.writeFileSync(`${process.env.CHAVANNI_STATIC_OUT_DIR}/partial.txt`, "broken");',
        "process.exit(1);",
      ].join("\n"),
      "OLD_BUILD"
    );

    const res = spawnSync(process.execPath, [repo.script], { encoding: "utf8" });
    expect(res.status).toBe(1);
    expect(fs.readFileSync(path.join(repo.staticDir, "index.html"), "utf8")).toBe("OLD_BUILD");
    expect(fs.readdirSync(repo.webDir).filter((name) => name.startsWith(".static-"))).toEqual([]);
  });

  it("ignores inherited CHAVANNI_STATIC_OUT_DIR so it cannot replace an unrelated folder", () => {
    const repo = makeFakeRepo(
      [
        'import fs from "node:fs";',
        "fs.mkdirSync(process.env.CHAVANNI_STATIC_OUT_DIR, { recursive: true });",
        'fs.writeFileSync(`${process.env.CHAVANNI_STATIC_OUT_DIR}/index.html`, "NEW_BUILD");',
      ].join("\n"),
      "OLD_BUILD"
    );
    const unrelated = path.join(repo.root, "unrelated");
    fs.mkdirSync(unrelated, { recursive: true });
    fs.writeFileSync(path.join(unrelated, "keep.txt"), "precious", "utf8");

    const res = spawnSync(process.execPath, [repo.script], {
      encoding: "utf8",
      env: { ...process.env, CHAVANNI_STATIC_OUT_DIR: unrelated },
    });
    expect(res.status).toBe(0);
    expect(fs.readFileSync(path.join(unrelated, "keep.txt"), "utf8")).toBe("precious");
    expect(fs.readFileSync(path.join(repo.staticDir, "index.html"), "utf8")).toBe("NEW_BUILD");
    expect(fs.readdirSync(repo.webDir).filter((name) => name.startsWith(".static-"))).toEqual([]);
  });

  it("fails closed on a stale swap lock owned by a dead PID without touching static", () => {
    const repo = makeFakeRepo(
      [
        'import fs from "node:fs";',
        "fs.mkdirSync(process.env.CHAVANNI_STATIC_OUT_DIR, { recursive: true });",
        'fs.writeFileSync(`${process.env.CHAVANNI_STATIC_OUT_DIR}/index.html`, "BLOCKED");',
      ].join("\n"),
      "OLD_BUILD"
    );
    const lockDir = path.join(repo.webDir, ".static-swap.lock");
    fs.mkdirSync(lockDir);
    // PID 999999 is not alive on POSIX hosts.
    fs.writeFileSync(path.join(lockDir, "owner"), "999999:deadbeef\n", "utf8");

    const res = spawnSync(process.execPath, [repo.script], { encoding: "utf8" });
    expect(res.status).not.toBe(0);
    expect(res.stderr).toContain("dead PID 999999");
    expect(fs.readFileSync(path.join(repo.staticDir, "index.html"), "utf8")).toBe("OLD_BUILD");
    expect(fs.existsSync(lockDir)).toBe(true);
    expect(
      fs.readdirSync(repo.webDir).filter((name) => name.startsWith(".static-stage-"))
    ).toEqual([]);
  });

  it("serializes concurrent builds cleanly with no corrupt output or leftover lock dirs", async () => {
    const repo = makeFakeRepo(
      [
        'import fs from "node:fs";',
        "const label = process.argv[3] || 'build';",
        "fs.mkdirSync(process.env.CHAVANNI_STATIC_OUT_DIR, { recursive: true });",
        "fs.writeFileSync(`${process.env.CHAVANNI_STATIC_OUT_DIR}/index.html`, `BUILT_${label}`);",
      ].join("\n"),
      "INITIAL"
    );

    const runOne = (label) =>
      new Promise((resolve, reject) => {
        const child = spawn(process.execPath, [repo.script, label], { stdio: "ignore" });
        child.once("error", reject);
        child.once("exit", (code) => resolve(code));
      });

    const codes = await Promise.all(["A", "B", "C", "D"].map(runOne));
    expect(codes).toEqual([0, 0, 0, 0]);
    const html = fs.readFileSync(path.join(repo.staticDir, "index.html"), "utf8");
    expect(["BUILT_A", "BUILT_B", "BUILT_C", "BUILT_D"]).toContain(html);
    expect(fs.readdirSync(repo.webDir).filter((name) => name.startsWith(".static-"))).toEqual([]);
  });
});
