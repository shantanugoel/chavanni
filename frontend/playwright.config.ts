import fs from "node:fs";
import { chromium, defineConfig } from "@playwright/test";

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
