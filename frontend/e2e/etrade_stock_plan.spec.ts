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

let server: AppServer;
let fixtureDir: string;

function buildSyntheticFixtures(dir: string): void {
  const repoRoot = path.resolve(process.cwd(), "..");
  const script = `
import pathlib, sys
sys.path.insert(0, str(pathlib.Path(sys.argv[1])))
from tests.ingest.test_etrade_stock_plan import (
    make_benefit_history_xlsx,
    make_by_benefit_type_xlsx,
    make_cash_transactions_xlsx,
)
out = pathlib.Path(sys.argv[2])
for name, day in (("Partner_2023.xlsx", "12/29/2023"), ("Partner_2024.xlsx", "06/28/2024")):
    (out / name).write_bytes(
        make_benefit_history_xlsx(
            espp_rows=[{"record_type": "Purchase", "symbol": "ACME", "purchase_date": day, "purchase_price": "$85.00", "purchased_qty": 7, "tax_collection_shares": 0, "net_shares": 7, "discount_pct": "15%", "purchase_date_fmv": "$100.00"}]
        )
    )
(out / "ByBenefitType.xlsx").write_bytes(make_by_benefit_type_xlsx())
(out / "02_BenefitHistory.xlsx").write_bytes(
    make_benefit_history_xlsx(
        rs_rows=[
            {"record_type": "Grant", "symbol": "ACME", "grant_number": "GR-1001", "granted_qty": 40},
            {"record_type": "Event", "symbol": "ACME", "grant_number": "GR-1001", "event_date": "05/15/2025", "event_type": "Shares released", "event_qty": 26},
            {"record_type": "Event", "symbol": "ACME", "grant_number": "GR-1001", "event_date": "08/10/2025", "event_type": "Shares sold", "event_qty": 5},
            {"record_type": "Vest Schedule", "symbol": "ACME", "grant_number": "GR-1001", "vest_period": "1", "vest_date": "05/15/2025", "released_qty": 40, "released_amount": 0, "total_taxes_paid": 1400},
            {"record_type": "Tax Withholding", "symbol": "ACME", "grant_number": "GR-1001", "vest_period": "1", "tax_description": "Federal", "taxable_gain": 4000, "effective_tax_rate": "35%", "withholding_amount": 1400},
        ],
        options_rows=[
            {"record_type": "Grant", "symbol": "ACME", "grant_number": "OPT-1"},
        ],
    )
)
(out / "01_Cash_Transactions_2025.xlsx").write_bytes(
    make_cash_transactions_xlsx([
        ("06/01/2025", "ACME CORP REC 05/15/2025 PAY 06/01/2025", 100.00),
        ("06/01/2025", "ACME CORP NON RESIDENT WITHHOLDING", -25.00),
    ])
)
`;
  execFileSync("uv", ["run", "python", "-c", script, repoRoot, dir], {
    cwd: repoRoot,
    stdio: "pipe",
  });
}

test.beforeAll(async () => {
  fixtureDir = fs.mkdtempSync(path.join(os.tmpdir(), "chv-etrade-e2e-"));
  buildSyntheticFixtures(fixtureDir);
  server = await startServer({ dataset: "empty" });
  // Disable per-holding Yahoo lookups so importing a new USD share in the offline E2E test
  // never triggers a background Yahoo Finance price fetch.
  server.runPython([
    "-c",
    "import os, sqlite3; conn = sqlite3.connect(os.path.join(os.environ['CHAVANNI_DATA_DIR'], 'chavanni.db')); conn.execute(\"INSERT OR REPLACE INTO app_settings(key, value, updated_at) VALUES ('per_holding_lookups_enabled', 'false', '2026-01-01T00:00:00Z')\"); conn.commit(); conn.close()",
  ]);
});

test.afterAll(async () => {
  fs.rmSync(fixtureDir, { recursive: true, force: true });
  if (!server) return;
  try {
    server.assertNoOutside("during E*TRADE Stock Plan browser checks");
  } finally {
    await disposeServer(server);
  }
});

test("E*TRADE wrong-file guidance, mixed-batch upload, and Data Health reminder in dark mode and phone width", async ({
  page,
}) => {
  await page.addInitScript(() => {
    localStorage.setItem("chavanni_look", "passbook");
    localStorage.setItem("chavanni_theme", "dark");
  });
  await signInWithCreateSession(server, page.context());

  await page.setViewportSize({ width: 1280, height: 850 });
  await page.goto(`${server.url}/inbox?tab=upload`);

  // 1. Expand "How to export your statements" and check E*TRADE guide card
  const guideBtn = page.getByRole("button", { name: /How to export your statements/i });
  await expect(guideBtn).toBeVisible();
  await guideBtn.click();
  await expect(page.getByText(/E\*TRADE Stock Plan \(RSU, ESPP & Dividends\)/i)).toBeVisible();

  // 2. Upload wrong file ByBenefitType.xlsx -> At Work guidance, no "Match the columns yourself"
  const fileInput = page.locator('input[type="file"]');
  await fileInput.setInputFiles(path.join(fixtureDir, "ByBenefitType.xlsx"));
  await page.getByRole("button", { name: /^Preview/i }).click();
  await expect(page.getByText(/ByBenefitType summary workbook/i)).toBeVisible();
  await expect(page.getByRole("button", { name: /Match the columns yourself/i })).toHaveCount(0);

  // 3. Clear and upload 01_Cash_Transactions_2025.xlsx + 02_BenefitHistory.xlsx together
  await page.getByRole("button", { name: /Clear all/i }).click();
  await fileInput.setInputFiles([
    path.join(fixtureDir, "01_Cash_Transactions_2025.xlsx"),
    path.join(fixtureDir, "02_BenefitHistory.xlsx"),
  ]);
  await page.getByRole("button", { name: /Preview 2 files/i }).click();
  await expect(page.getByText(/02_BenefitHistory\.xlsx/i).first()).toBeVisible();

  // Fill allow-listed PAN for the shared E*TRADE account
  const panInput = page.getByPlaceholder("ABCDE1234F").first();
  await expect(panInput).toBeVisible();
  await panInput.fill("ABCDE1234F");

  // Commit batch: BenefitHistory commits first, post-commit notice shows Options skip,
  // and Cash auto-re-previews offering "Same as ACME".
  const commitBtn = page.getByRole("button", { name: /Commit/i }).first();
  await expect(commitBtn).toBeEnabled({ timeout: 10000 });
  await commitBtn.click();

  await expect(page.getByText(/Skipped E\*TRADE Options sheet/i)).toBeVisible({ timeout: 15000 });
  const linkAcmeBtn = page.getByRole("button", { name: /Same as ACME/i });
  await expect(linkAcmeBtn).toBeVisible({ timeout: 15000 });
  await linkAcmeBtn.click();

  // Commit the linked Cash Transactions file
  const commitCashBtn = page.getByRole("button", { name: /Commit/i }).first();
  await expect(commitCashBtn).toBeEnabled({ timeout: 10000 });
  await commitCashBtn.click();
  await expect(page.getByText(/Committed 1 file/i)).toBeVisible({ timeout: 15000 });

  const desktopIssues: string[] = [];
  await addOverflowFailures(page, "E*TRADE Inbox desktop dark", desktopIssues);
  await addAxeFailures(page, "E*TRADE Inbox desktop dark", desktopIssues);
  expect(desktopIssues).toEqual([]);

  // 4. Open Quality (Data Health) and verify missing G&L_Expanded.xlsx reminder appears
  await page.getByRole("navigation", { name: "Primary" }).getByRole("button", { name: "Quality" }).click();
  await expect(page.getByText(/E\*TRADE sales report missing/i)).toBeVisible({ timeout: 10000 });

  // Phone width check (390px)
  await page.setViewportSize({ width: 390, height: 844 });
  const phoneIssues: string[] = [];
  await addOverflowFailures(page, "E*TRADE Quality phone dark", phoneIssues);
  expect(phoneIssues).toEqual([]);
});

test("a second person's stock plan files wait for one owner choice", async ({ page }) => {
  await signInWithCreateSession(server, page.context());
  await page.goto(`${server.url}/inbox?tab=upload`);
  await page
    .locator('input[type="file"]')
    .setInputFiles([
      path.join(fixtureDir, "Partner_2023.xlsx"),
      path.join(fixtureDir, "Partner_2024.xlsx"),
    ]);
  await page.getByRole("button", { name: "Preview 2 files" }).click();

  await expect(page.getByText("Choose whose files these are")).toBeVisible();
  await expect(page.getByText(/covers all 2 files/)).toBeVisible();
  await expect(page.getByRole("button", { name: "Fix 1 missing point first" })).toBeDisabled();

  await page.getByRole("combobox", { name: "PAN for E*TRADE STOCK-PLAN" }).click();
  await page.getByRole("option", { name: "Other PAN…" }).click();
  let previewed = 0;
  page.on("response", (response) => {
    if (response.url().endsWith("/api/imports/preview")) previewed += 1;
  });
  const panInput = page.getByRole("textbox", { name: "PAN for E*TRADE STOCK-PLAN" });
  await panInput.fill("FGHIJ5678K");
  await panInput.press("Enter");
  // Both files are previewed again for the chosen person, into that person's own account.
  await expect.poll(() => previewed).toBe(2);
  await expect(page.getByText(/E\*TRADE · STOCK-PLAN-678K \(/)).toBeVisible();
  const commit = page.getByRole("button", { name: /^Commit/ }).first();
  await expect(commit).toBeEnabled({ timeout: 10000 });
  await commit.click();
  await expect(page.getByText(/Committed 2 files/)).toBeVisible({ timeout: 15000 });

  const saved = server.runPython([
    "-c",
    "import os, sqlite3; conn = sqlite3.connect(os.path.join(os.environ['CHAVANNI_DATA_DIR'], 'chavanni.db')); print(conn.execute(\"SELECT a.external_id, a.owner_pan, count(*) FROM ledger_events le JOIN accounts a ON a.id = le.account_id WHERE a.external_id = 'STOCK-PLAN-678K' GROUP BY a.id\").fetchall())",
  ]);
  expect(saved).toContain("('STOCK-PLAN-678K', 'FGHIJ5678K', 2)");
});
