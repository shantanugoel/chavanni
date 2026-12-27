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
const MISSING_SALE_FY = "2019-20";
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

// Shares vested in 2018, before the bundled rates start, and were sold in 2019 and 2025. Benefit
// History lists both sales; only the 2025 Gains & Losses file is imported.
const STOCK_PLAN = `
import pathlib, sys
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw
from chavanni.core.ingest.pipeline import commit_import, preview_import
from chavanni.core.tax.residency import set_tax_residency
from tests.ingest.test_etrade_stock_plan import make_benefit_history_xlsx, make_gl_expanded_xlsx

grant = {"symbol": "ACME", "grant_number": "GR-1"}
vest = {**grant, "vest_period": "1"}
history = make_benefit_history_xlsx(rs_rows=[
    {**grant, "record_type": "Grant", "granted_qty": 100, "grant_sellable_qty": 10},
    {**grant, "record_type": "Event", "event_date": "05/15/2018", "event_type": "Shares released", "event_qty": 100},
    {**grant, "record_type": "Event", "event_date": "06/20/2019", "event_type": "Shares sold", "event_qty": 40},
    {**grant, "record_type": "Event", "event_date": "08/11/2025", "event_type": "Shares sold", "event_qty": 50},
    {**vest, "record_type": "Vest Schedule", "vest_date": "05/15/2018", "released_qty": 100, "released_amount": 0, "total_taxes_paid": 0},
    {**vest, "record_type": "Tax Withholding", "tax_description": "Fed", "taxable_gain": 5000, "effective_tax_rate": "0%", "withholding_amount": 0},
])

def gains(day, qty):
    return make_gl_expanded_xlsx([{"symbol": "ACME", "plan_type": "RS", "qty": qty, "date_sold": day,
        "proceeds_per_share": 120, "total_proceeds": qty * 120, "order_number": "ORD-" + day}])

cfg = Config.load()
conn = connect_rw(cfg.db_path)
pans = {"broker:E*TRADE:STOCK-PLAN": "PQRST6789K"}
for name, data in (("BenefitHistory.xlsx", history), ("GL_2025.xlsx", gains("08/11/2025", 50))):
    commit_import(conn, cfg, preview_import(conn, data, name, pan_confirmations=pans), data, pan_confirmations=pans)
set_tax_residency(conn, "PQRST6789K", "2025-26", True)
conn.commit()
pathlib.Path(sys.argv[1]).write_bytes(gains("06/20/2019", 40))
`;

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

test("a sale waits for the earlier E*TRADE sales, then for the employer's value", async ({ page }) => {
  test.setTimeout(180_000);
  const plan = await startServer({ dataset: "empty" });
  const issues: string[] = [];
  try {
    plan.runPython([
      "-c",
      "from chavanni.core.config import Config; from chavanni.core.db.connect import connect_rw; " +
        "from chavanni.core.settings import set_app_settings; " +
        "set_app_settings(connect_rw(Config.load().db_path), {'per_holding_lookups_enabled': 'false'})",
    ]);
    const missingFile = path.join(plan.temp.root, "GL_2019.xlsx");
    plan.runPython(["-c", STOCK_PLAN, missingFile]);
    await signInWithCreateSession(plan, page.context());

    await page.goto(`${plan.url}/tax`);
    await choose(page.getByLabel("Financial Year"), FY);
    await expect(page.getByText(/enter the ACME sales of 2019 by hand/).first()).toBeVisible();
    await expect(page.getByRole("button", { name: /employer value/i })).toHaveCount(0);
    await checkLooks(page, "6-earlier-sales-missing", issues);
    // The missing sale's own tax year lists it too.
    await choose(page.getByLabel("Financial Year"), MISSING_SALE_FY);
    await expect(page.getByText(/40 on 2019-06-20/).first()).toBeVisible();
    await checkLooks(page, "6b-sale-not-recorded", issues);
    await page.getByRole("button", { name: "Open Inbox" }).click();
    await expect(page).toHaveURL(/inbox\?.*tab=upload/);

    await page.locator('input[type="file"]').setInputFiles(missingFile);
    await page.getByRole("button", { name: /^Preview/i }).click();
    await page.getByRole("combobox", { name: "PAN for E*TRADE STOCK-PLAN" }).click();
    await page.getByRole("option", { name: /789K/ }).click();
    const commit = page.getByRole("button", { name: /Commit/i }).first();
    await expect(commit).toBeEnabled({ timeout: 10_000 });
    await commit.click();
    await expect(page.getByText(/Committed 1 file|Imported/i).first()).toBeVisible({ timeout: 15_000 });

    await page.goto(`${plan.url}/tax`);
    await choose(page.getByLabel("Financial Year"), FY);
    await expect(
      page.getByText(/used for salary tax\. Or enter the USD exchange rate for 2018-04-30/).first()
    ).toBeVisible();
    await checkLooks(page, "7-employer-value-before-rate", issues);
    await page.getByRole("button", { name: "Enter employer value" }).click();
    await page.getByLabel(/Full market value per share/).fill("3,400");
    await page.getByRole("button", { name: "Save value" }).click();
    await expect(page.getByRole("button", { name: "Enter employer value" })).toHaveCount(0);
    await expect(page.getByText("₹1,70,000.00").first()).toBeVisible();
    expect(issues).toEqual([]);
    plan.assertNoOutside("during E*TRADE missing sales browser checks");
  } finally {
    await disposeServer(plan);
  }
});

// One person's sale waits for a rate the bundled rates lack; the other's waits for an answer.
const GAPS_CSV = [
  "account,pan,kind,ticker,name,event_type,trade_date,quantity,price,amount,fees,currency",
  "E2E-A,ABCDE1234F,equity,OLDX,Old Buy Inc,BUY,2018-05-15,10,50,500,0,USD",
  "E2E-A,ABCDE1234F,equity,SHRT,Short Sale Inc,BUY,2024-01-15,10,100,1000,0,USD",
  "E2E-A,ABCDE1234F,equity,SHRT,Short Sale Inc,SELL,2026-02-16,15,60,900,0,USD",
  "E2E-B,FGHIJ5678K,equity,STFF,Staff Shares Inc,RSU_VEST,2025-02-20,10,100,1000,0,USD",
  "E2E-B,FGHIJ5678K,equity,STFF,Staff Shares Inc,SELL,2026-02-16,4,150,600,0,USD",
  "",
].join("\n");

test("Quality opens the right person's residency question and the rate form for the missing day", async ({
  page,
}) => {
  test.setTimeout(180_000);
  const gaps = await startServer({ dataset: "empty" });
  const issues: string[] = [];
  try {
    gaps.runPython([
      "-c",
      "from chavanni.core.config import Config; from chavanni.core.db.connect import connect_rw; " +
        "from chavanni.core.settings import set_app_settings; " +
        "set_app_settings(connect_rw(Config.load().db_path), {'per_holding_lookups_enabled': 'false'})",
    ]);
    const csv = path.join(gaps.temp.root, "gaps.csv");
    fs.writeFileSync(csv, GAPS_CSV, { mode: 0o600 });
    gaps.runPython([path.resolve("e2e/prepare_dataset.py"), "--csv", csv]);
    await signInWithCreateSession(gaps, page.context());
    const openQuality = () =>
      page.getByRole("navigation", { name: "Primary" }).getByRole("button", { name: /^Quality/ }).click();

    await page.goto(gaps.url);
    await openQuality();
    await expect(page.getByText(`Not answered for ******678K in FY ${FY}.`)).toBeVisible();
    await expect(page.getByText("A split may also not be recorded.")).toBeVisible();
    await checkLooks(page, "8-quality-requests", issues);
    await page.getByRole("link", { name: /Answer on the Tax page/ }).first().click();
    const panel = page.getByRole("region", { name: "Foreign shares and dividends" });
    await expect(panel).toContainText(`resident and ordinarily resident in India in FY ${FY}?`);
    await expect(panel).toBeInViewport();
    await expect(page.getByLabel("PAN scope")).toContainText("678K");
    await expect(page.getByRole("dialog")).toHaveCount(0);
    expect(page.url()).not.toContain("instrument=");
    await checkLooks(page, "9-residency-from-quality", issues);

    await openQuality();
    await choose(page.getByLabel("PAN scope"), /234F/);
    await page.getByRole("link", { name: /Enter exchange rate/ }).first().click();
    const form = page.locator("form").filter({ hasText: "Enter a rate by hand" });
    const rate = page.getByLabel("USD → INR (₹)");
    await expect(rate).toBeFocused();
    await expect(rate).toBeInViewport();
    await expect(form.getByLabel("Date")).toHaveValue("2018-05-15");
    if (SHOTS) await page.screenshot({ path: path.join(SHOTS, "10-rate-form-in-view.png") });
    await checkLooks(page, "10-rate-form", issues);
    await rate.fill("67.50");
    await page.getByRole("button", { name: "Save rate" }).click();
    await openQuality();
    await expect(page.getByRole("link", { name: /Enter exchange rate/ })).toHaveCount(0);

    await page.goto(`${gaps.url}/holdings`);
    await page.getByRole("tab", { name: /Open lots/ }).click();
    await expect(page.getByText(/^Unknown\. Company share or fund\? Answer in its Holdings panel/).first()).toBeVisible();
    await checkLooks(page, "11-lot-terms", issues);
    expect(issues).toEqual([]);
    gaps.assertNoOutside("during foreign share request browser checks");
  } finally {
    await disposeServer(gaps);
  }
});
