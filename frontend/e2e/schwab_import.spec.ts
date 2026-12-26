import { execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import {
  disposeServer,
  expect,
  signInWithCreateSession,
  startServer,
  test,
  type AppServer,
} from "./fixtures";
import { addAxeFailures, addOverflowFailures } from "./uiChecks";

const AWARDS = "EquityAwardsCenter_Transactions_20250601.csv";
const BROKERAGE = "Individual_XXX123_Transactions_20250601.csv";
// Both made-up files, and an Equity Details workbook that Chavanni can't import.
const FILES = `
import pathlib, sys
from tests.ingest.test_schwab import (
    _equity_details, award_row, awards_csv, brokerage_csv, sample_awards, sample_brokerage, trade,
)
out = pathlib.Path(sys.argv[1])
(out / "${AWARDS}").write_bytes(sample_awards())
(out / "${BROKERAGE}").write_bytes(sample_brokerage())
(out / "EquityDetails.xlsx").write_bytes(_equity_details(5))
(out / "Partner_Transactions.csv").write_bytes(
    awards_csv([award_row("04/17/2025", "Dividend", "$240.00", Description="Credit")])
)
(out / "Changed_XXX123_Transactions.csv").write_bytes(
    brokerage_csv([trade("05/07/2025", "Sell", "1", "$240.00", "$239.00", fees="$1.00")])
)
`;

let server: AppServer;
let fixtureDir: string;

test.beforeAll(async () => {
  fixtureDir = fs.mkdtempSync(path.join(os.tmpdir(), "chv-schwab-e2e-"));
  execFileSync("uv", ["run", "python", "-c", FILES, fixtureDir], {
    cwd: path.resolve(process.cwd(), ".."),
    env: { ...process.env, PYTHONPATH: "." },
    stdio: "pipe",
  });
  server = await startServer({ dataset: "empty" });
  // New US shares would otherwise ask Yahoo Finance for prices.
  server.runPython([
    "-c",
    "import os, sqlite3; conn = sqlite3.connect(os.path.join(os.environ['CHAVANNI_DATA_DIR'], 'chavanni.db')); conn.execute(\"INSERT OR REPLACE INTO app_settings(key, value, updated_at) VALUES ('per_holding_lookups_enabled', 'false', '2026-01-01T00:00:00Z')\"); conn.commit(); conn.close()",
  ]);
});

test.afterAll(async () => {
  fs.rmSync(fixtureDir, { recursive: true, force: true });
  if (!server) return;
  try {
    server.assertNoOutside("during Schwab browser checks");
  } finally {
    await disposeServer(server);
  }
});

test("both Schwab files import, the missing vest is asked for, and rows not added stay in History", async ({
  page,
}) => {
  await signInWithCreateSession(server, page.context());
  await page.setViewportSize({ width: 1280, height: 850 });
  await page.goto(`${server.url}/inbox?tab=upload`);

  const fileInput = page.locator('input[type="file"]');
  await fileInput.setInputFiles(path.join(fixtureDir, "EquityDetails.xlsx"));
  await page.getByRole("button", { name: /^Preview/i }).click();
  await expect(page.getByText(/Equity Details report/i)).toBeVisible();
  await expect(page.getByRole("button", { name: /Match the columns yourself/i })).toHaveCount(0);
  await page.getByRole("button", { name: /Clear all/i }).click();

  await fileInput.setInputFiles([path.join(fixtureDir, AWARDS), path.join(fixtureDir, BROKERAGE)]);
  await page.getByRole("button", { name: "Preview 2 files" }).click();
  await expect(page.getByText(/award C000001, vested 2021-01-25 at \$80\.00/)).toBeVisible();
  const pans = page.getByPlaceholder("ABCDE1234F");
  await expect(pans).toHaveCount(2);
  // A filled one becomes the account's confirmed owner.
  await pans.first().fill("ABCDE1234F");
  await expect(pans).toHaveCount(1);
  await pans.first().fill("ABCDE1234F");
  await page.getByRole("button", { name: /Commit/ }).first().click();
  await expect(page.getByText(/Committed 2 files/)).toBeVisible({ timeout: 15000 });

  await page.goto(`${server.url}/inbox?tab=history`);
  const toggle = page.getByRole("button", { name: "2 rows not added" });
  await toggle.click();
  const listed = page.getByRole("list", { name: `Rows not added from ${BROKERAGE}` });
  await expect(listed.getByRole("listitem")).toHaveCount(2);
  await expect(listed).toContainText("Record the split for XMPL");
  const issues: string[] = [];
  await addOverflowFailures(page, "History desktop", issues);
  await addAxeFailures(page, "History desktop", issues);
  await page.setViewportSize({ width: 390, height: 844 });
  await addOverflowFailures(page, "History phone", issues);
  expect(issues).toEqual([]);

  await page.setViewportSize({ width: 1280, height: 850 });
  await page.goto(`${server.url}/health`);
  const asked = page.getByText(/12\.5 shares of award C000001/).first();
  await expect(asked).toBeVisible();

  await page.goto(`${server.url}/holdings`);
  await page.getByRole("button", { name: "Add transaction / asset" }).click();
  const form = page.locator("form");
  await form.getByLabel("Currency").selectOption("USD");
  await form.getByLabel("Event type").selectOption("RSU_VEST");
  await form.getByLabel("Instrument name").fill("ACME");
  await form.getByLabel(/^Ticker/).fill("ACME");
  await form
    .getByLabel("Account", { exact: true })
    .selectOption({ label: "Charles Schwab · EQUITY-AWARDS" });
  await form.getByLabel(/date/i).first().fill("2021-01-25");
  await form.getByLabel("Shares vested").fill("13");
  await form.getByLabel(/Market value per share/).fill("80");
  await form.getByRole("button", { name: "Save transaction" }).click();

  await expect(page.getByRole("row", { name: /ACME/ })).toContainText("0.5");
  await page.goto(`${server.url}/health`);
  await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
  await expect(asked).toHaveCount(0);
});

test("a partner's awards file waits for its owner, and a changed sale is shown in dollars", async ({
  page,
}) => {
  await signInWithCreateSession(server, page.context());
  await page.goto(`${server.url}/inbox?tab=upload`);
  const fileInput = page.locator('input[type="file"]');
  await fileInput.setInputFiles(path.join(fixtureDir, "Partner_Transactions.csv"));
  await page.getByRole("button", { name: /^Preview/i }).click();
  await expect(page.getByText("Choose whose file this is", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Fix 1 missing point first" })).toBeDisabled();

  await page.getByRole("button", { name: /Clear all/i }).click();
  await fileInput.setInputFiles(path.join(fixtureDir, "Changed_XXX123_Transactions.csv"));
  await page.getByRole("button", { name: /^Preview/i }).click();
  const clash = page.getByText(/Same-day SELL exists/);
  await expect(clash).toContainText("1 units, $110.00)");
  await page.getByRole("button", { name: "Privacy" }).click();
  await expect(clash).toContainText("$••••");
  await expect(clash).not.toContainText("110.00");
});
