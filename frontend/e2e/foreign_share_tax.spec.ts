import fs from "node:fs";
import path from "node:path";
import type { Page } from "@playwright/test";
import {
  disposeServer,
  expect,
  signInWithCreateSession,
  startServer,
  test,
  type AppServer,
} from "./fixtures";
import { addAxeFailures, addOverflowFailures, choose } from "./uiChecks";

const FY = "2025-26";
const SHOTS = process.env.CHAVANNI_E2E_SHOTS;

// Rates are the bundled SBI TT buying rates; every rupee figure below is worked out from them.
const CSV = [
  "account,pan,kind,ticker,name,event_type,trade_date,quantity,price,amount,fees,currency,foreign_tax_withheld,dividend_tax_country",
  "E2E-US,ABCDE1234F,equity,EXMP,Example Inc,BUY,2024-01-15,10,150,1500,0,USD,,",
  "E2E-US,ABCDE1234F,equity,EXMP,Example Inc,DIVIDEND,2025-06-12,0,0,100,0,USD,25,US",
  "E2E-US,ABCDE1234F,equity,EXMP,Example Inc,SELL,2026-02-16,10,220,2200,0,USD,,",
  "E2E-US,ABCDE1234F,equity,STFF,Staff Shares Inc,RSU_VEST,2025-02-20,10,100,1000,0,USD,,",
  "E2E-US,ABCDE1234F,equity,STFF,Staff Shares Inc,SELL,2026-02-16,10,150,1500,0,USD,,",
  "",
].join("\n");

let server: AppServer;

test.beforeAll(async () => {
  server = await startServer({ dataset: "empty" });
  // A foreign share is otherwise looked up on Yahoo Finance for its price and splits.
  server.runPython([
    "-c",
    "from chavanni.core.config import Config; from chavanni.core.db.connect import connect_rw; " +
      "from chavanni.core.settings import set_app_settings; " +
      "set_app_settings(connect_rw(Config.load().db_path), {'per_holding_lookups_enabled': 'false'})",
  ]);
  const csv = path.join(server.temp.root, "foreign.csv");
  fs.writeFileSync(csv, CSV, { mode: 0o600 });
  server.runPython([path.resolve("e2e/prepare_dataset.py"), "--csv", csv]);
});

test.afterAll(async () => {
  if (!server) return;
  try {
    server.assertNoOutside("during foreign share tax browser checks");
  } finally {
    await disposeServer(server);
  }
});

async function openTax(page: Page): Promise<void> {
  await page.goto(`${server.url}/tax`);
  await choose(page.getByLabel("Financial Year"), FY);
}

async function checkLooks(page: Page, label: string, issues: string[]): Promise<void> {
  for (const [size, width, height] of [["desktop", 1280, 900], ["phone", 390, 844]] as const) {
    await page.setViewportSize({ width, height });
    for (const theme of ["light", "dark"] as const) {
      await page.evaluate((t) => localStorage.setItem("chavanni_theme", t), theme);
      await page.emulateMedia({ colorScheme: theme });
      await page.evaluate((t) => document.documentElement.setAttribute("data-theme", t), theme);
      await addOverflowFailures(page, `${label} ${size} ${theme}`, issues);
      await addAxeFailures(page, `${label} ${size} ${theme}`, issues);
      if (SHOTS) {
        await page.screenshot({
          path: path.join(SHOTS, `${label}-${size}-${theme}.png`),
          fullPage: true,
        });
      }
    }
  }
  await page.setViewportSize({ width: 1280, height: 900 });
}

test("foreign sales are left out until residency and share kind are answered, then show both methods", async ({
  page,
}) => {
  test.setTimeout(180_000);
  const issues: string[] = [];
  await signInWithCreateSession(server, page.context());
  await openTax(page);
  const panel = page.getByRole("region", { name: "Foreign shares and dividends" });
  await expect(panel).toContainText("Best effort, not verified.");
  await expect(panel).toContainText("left out until you answer");
  await expect(page.getByText(/exchange rate on each trade day\. They aren't tax figures/)).toHaveCount(2);
  await checkLooks(page, "1-residency-question", issues);
  await panel.getByRole("button", { name: "Yes" }).click();
  await expect(panel.getByRole("button", { name: "Yes" })).toHaveAttribute("aria-pressed", "true");

  // Staff shares are company shares already; the bought one could be a fund.
  await page.getByRole("navigation", { name: "Primary" }).getByRole("button", { name: /^Quality/ }).click();
  const question = page.getByRole("group", {
    name: "Is Example Inc a company share, or an ETF or fund?",
  });
  await expect(question).toBeVisible();
  await expect(page.getByRole("group", { name: /Is Staff Shares Inc a company/ })).toHaveCount(0);
  await checkLooks(page, "2-company-or-fund", issues);
  await question.getByRole("button", { name: "Company share" }).click();
  await page.getByRole("button", { name: "Save 1 answer" }).click();
  await expect(question).toHaveCount(0);

  await openTax(page);
  await page
    .getByRole("button", { name: /^Show rules, cost source and assumptions for Example Inc/ })
    .click();
  await checkLooks(page, "3-both-methods", issues);

  await page.getByRole("button", { name: /employer value/i }).first().click();
  await expect(page.getByLabel(/Full market value per share/)).toBeVisible();
  await checkLooks(page, "4-employer-value", issues);
  await page.getByLabel(/Full market value per share/).fill("8,700");
  await page.getByRole("button", { name: "Save value" }).click();
  await expect(page.getByLabel(/Full market value per share/)).toHaveCount(0);

  await page.getByRole("tab", { name: /^Dividends & Interest/ }).click();
  await page.getByRole("button", { name: /^Show tax rules and assumptions for Example Inc/ }).click();
  await checkLooks(page, "5-dividends", issues);

  const download = page.waitForEvent("download");
  await page.getByRole("link", { name: "Download tax pack" }).click();
  const pack = await (await download).path();
  const names = server.runPython([
    "-c",
    "import sys, zipfile; print(' '.join(zipfile.ZipFile(sys.argv[1]).namelist()))",
    pack,
  ]);
  expect(names).toContain("foreign_sales.csv");
  expect(names).toContain("foreign_dividends.csv");
  if (SHOTS) fs.copyFileSync(pack, path.join(SHOTS, "tax-pack.zip"));
  expect(issues).toEqual([]);
});
