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

export default defineConfig({
  testDir: "./e2e",
  // Each run gets its own trace folder so two runs in one checkout do not overwrite each other.
  outputDir: path.resolve(CONFIG_DIR, "test-results", `run-${process.pid}`),
  fullyParallel: false,
  workers: 1,
  timeout: 60_000,
  expect: { timeout: 10_000 },
  reporter: [["list"]],
  use: {
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
  },
  projects: [{ name: "chromium", use: { browserName: "chromium" } }],
});
