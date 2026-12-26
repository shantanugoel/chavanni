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

const CSV = [
  "account,pan,kind,ticker,name,event_type,trade_date,quantity,price,amount,fees,currency,foreign_tax_withheld,dividend_tax_country",
  "E2E-US,ABCDE1234F,equity,EXMP,Example Inc,BUY,2023-03-15,10,100,1000,0,USD,,",
  "E2E-US,ABCDE1234F,equity,EXMP,Example Inc,BUY,2024-05-20,5,120,600,0,USD,,",
  "E2E-US,ABCDE1234F,equity,EXMP,Example Inc,DIVIDEND,2025-09-15,0,0,30,0,USD,7.50,US",
  "E2E-US,ABCDE1234F,equity,EXMP,Example Inc,SELL,2025-10-15,4,160,640,0,USD,,",
  "E2E-US,ABCDE1234F,equity,STFF,Staff Shares Inc,RSU_VEST,2025-02-20,10,100,1000,0,USD,,",
  "",
].join("\n");

// A close for each US trading day of 2025, except one day of the staff shares. 1 January 2025 was a
// holiday, so it takes the close of the day before.
const PRICES = `
from datetime import date, timedelta
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.settings import set_app_settings
from chavanni.core.us_market_days import is_us_trading_day

conn = connect_rw(Config.load().db_path)
set_app_settings(conn, {"per_holding_lookups_enabled": "false"})
with write_tx(conn):
    for ticker, price in (("EXMP", 150), ("STFF", 110)):
        inst = conn.execute("SELECT id FROM instruments WHERE ticker = ?", (ticker,)).fetchone()[0]
        day = date(2024, 12, 31)
        while day.year <= 2025:
            if is_us_trading_day(day) and (ticker, day) != ("STFF", date(2025, 6, 3)):
                close = price + (20 if day == date(2025, 11, 3) else 0)
                conn.execute(
                    "INSERT INTO prices (instrument_id, as_of, source, price, currency) VALUES (?, ?, 'yahoo_us', ?, 'USD')",
                    (inst, day.isoformat(), str(close)),
                )
            day += timedelta(days=1)
`;

let server: AppServer;

test.beforeAll(async () => {
  server = await startServer({ dataset: "empty" });
  const csv = path.join(server.temp.root, "foreign.csv");
  fs.writeFileSync(csv, CSV, { mode: 0o600 });
  server.runPython([path.resolve("e2e/prepare_dataset.py"), "--csv", csv]);
  server.runPython(["-c", PRICES]);
});

test.afterAll(async () => {
  if (!server) return;
  try {
    server.assertNoOutside("during foreign assets browser checks");
  } finally {
    await disposeServer(server);
  }
});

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

test("Schedule FA figures wait for the residency answer, name a missing day, and go when it is no", async ({
  page,
}) => {
  test.setTimeout(180_000);
  const issues: string[] = [];
  await signInWithCreateSession(server, page.context());
  await page.goto(`${server.url}/tax`);
  await choose(page.getByLabel("Financial Year"), FY);
  await page.getByRole("tab", { name: "Foreign assets" }).click();

  const panel = page.getByRole("region", { name: "Foreign assets", exact: true });
  await expect(panel).toContainText("Best effort, not verified.");
  await expect(page.getByRole("heading", { name: "Schedule FA, table A3" })).toHaveCount(0);
  await checkLooks(page, "1-not-answered", issues);

  await panel.getByRole("button", { name: "Yes", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Schedule FA, table A3" })).toBeVisible();
  await expect(page.getByText(/1 January to 31 December 2025, for the FY 2025-26 return/)).toBeVisible();
  const table = page.getByRole("table");
  await expect(table.getByRole("row", { name: /Staff Shares Inc/ })).toContainText("—");
  const missing = page.getByRole("region", { name: "Missing for Schedule FA" });
  await expect(missing).toContainText("2025-06-03");
  await missing.getByRole("button", { name: "Get missing prices" }).click();
  await expect(missing).toContainText("Per-holding price lookups are off");
  await expect(missing.getByRole("listitem")).toHaveCount(1);
  await checkLooks(page, "2-yes-one-day-missing", issues);

  await table
    .getByRole("button", { name: /^Details for Example Inc, .* 2023-03-15/ })
    .click();
  await expect(table.getByText(/at each day's own rate to compare/).first()).toBeVisible();
  await checkLooks(page, "3-details", issues);

  await panel.getByRole("button", { name: "No", exact: true }).click();
  await expect(panel).toContainText("Schedule FA doesn't apply");
  await expect(page.getByRole("heading", { name: "Schedule FA, table A3" })).toHaveCount(0);
  await expect(page.getByRole("table")).toHaveCount(0);
  await checkLooks(page, "4-no", issues);
  expect(issues).toEqual([]);
});
