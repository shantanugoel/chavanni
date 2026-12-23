import AxeBuilder from "@axe-core/playwright";
import {
  disposeServer,
  expect,
  signInWithCreateSession,
  startServer,
  test,
  type AppServer,
} from "./fixtures";

let server: AppServer;

test.beforeAll(async () => {
  server = await startServer({ dataset: "default" });
});

test.afterAll(async () => {
  if (!server) return;
  try {
    server.assertNoOutside("during loans browser checks");
  } finally {
    await disposeServer(server);
  }
});

test("add a loan manually, detect EMIs from bank CSV, verify Overview net worth, and pass Axe", async ({
  page,
}) => {
  test.setTimeout(120_000);
  await page.setViewportSize({ width: 1280, height: 900 });
  await signInWithCreateSession(server, page.context());

  await page.goto(`${server.url}/holdings`);
  await page.getByRole("button", { name: "Loans", exact: true }).click();
  await expect(page.getByTestId("loans-panel")).toBeVisible();

  // 1. Add a loan manually.
  await page.getByRole("button", { name: "Add loan" }).click();
  await page.getByLabel("Loan name").fill("Sample Home Loan");
  await page.getByLabel("Lender (optional)").fill("Example Bank");
  await page.getByLabel("Loan account reference (optional)").fill("LN-2026-0001");
  await page.getByLabel("Principal amount (₹)").fill("1000000");
  await page.getByLabel("Annual interest rate % (optional)").fill("8.5");
  await page.getByLabel("Monthly EMI (₹, optional)").fill("25000");
  await page.getByRole("button", { name: "Save loan" }).click();

  await expect(page.getByText("Sample Home Loan")).toBeVisible();
  await expect(page.getByText(/••••0001/)).toBeVisible();

  // 2. Detect recurring EMIs from a synthetic bank CSV and confirm.
  await page.getByRole("button", { name: /Detect EMIs from bank statement/i }).click();
  const bankCsv = [
    "Date,Narration,Withdrawal Amt.,Deposit Amt.",
    "05/03/2026,NACH-DR-KOTAK PRIME AUTO EMI 101,14500.00,",
    "06/04/2026,NACH-DR-KOTAK PRIME AUTO EMI 102,14500.00,",
    "05/05/2026,NACH-DR-KOTAK PRIME AUTO EMI 103,14500.00,",
    "07/03/2026,ACH-DR-BSE STAR MF SIP GROWW,10000.00,",
    "07/04/2026,ACH-DR-BSE STAR MF SIP GROWW,10000.00,",
    "",
  ].join("\n");

  await page.locator('input[type="file"][accept*=".csv"]').setInputFiles({
    name: "sample_bank_statement.csv",
    mimeType: "text/csv",
    buffer: Buffer.from(bankCsv, "utf-8"),
  });
  await page.getByRole("button", { name: "Scan for EMIs" }).click();
  await expect(page.getByText("Kotak Mahindra Prime Car / auto loan")).toBeVisible();
  await expect(page.getByText(/high confidence/i)).toBeVisible();

  await page.getByRole("button", { name: /Confirm selected loans/i }).click();
  await expect(page.getByText(/Confirmed 1 new loan/i)).toBeVisible();

  // 3. Axe accessibility check on the populated Loans tab.
  const axe = await new AxeBuilder({ page }).analyze();
  const serious = axe.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
  expect(serious, JSON.stringify(serious, null, 2)).toEqual([]);

  // 4. Overview shows Assets - Loans summary without error alerts.
  await page.goto(`${server.url}/overview`);
  await expect(page.getByText(/Loans \(2\)/)).toBeVisible();
  await expect(page.getByRole("alert")).toHaveCount(0);
});
