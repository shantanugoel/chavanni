import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium, defineConfig } from "@playwright/test";

const CONFIG_DIR = path.dirname(fileURLToPath(import.meta.url));

const chromiumPath = chromium.executablePath();
if (!fs.existsSync(chromiumPath)) {
  throw new Error(
    `Playwright Chromium is not installed (expected ${chromiumPath}).\n` +
      "Install it with: pnpm --dir frontend test:e2e:install\n" +
      "This downloads the browser to the normal Playwright cache; no system packages are needed."
  );
}

const parsedWorkers = Number.parseInt(process.env.PLAYWRIGHT_WORKERS ?? "", 10);
const workers = Number.isFinite(parsedWorkers) && parsedWorkers > 0 ? parsedWorkers : 2;

export default defineConfig({
  testDir: "./e2e",
  // Each run gets its own trace folder so two runs in one checkout do not overwrite each other.
  outputDir: path.resolve(CONFIG_DIR, "test-results", `run-${process.pid}`),
  fullyParallel: false,
  // Each spec file starts its own servers on free ports in its own temporary folders, so two
  // files can run side by side safely and keep CI time down.
  workers,
  timeout: 60_000,
  expect: { timeout: 10_000 },
  reporter: [["list"]],
  use: {
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    // Without this, axe can measure a colour halfway through a fade and report a false contrast
    // problem on a busy computer.
    contextOptions: { reducedMotion: "reduce" },
  },
  projects: [{ name: "chromium", use: { browserName: "chromium" } }],
});
