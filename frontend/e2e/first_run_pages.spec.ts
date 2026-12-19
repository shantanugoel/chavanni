import fs from "node:fs";
import path from "node:path";
import type { Locator, Page } from "@playwright/test";
import {
  disposeServer,
  expect,
  signInWithCreateSession,
  startServer,
  test,
  type AppServer,
} from "./fixtures";
import { ONE_PAN } from "./testData";

const FORBIDDEN_TERMS = [
  "sqlite wal",
  "sqlite",
  "dpc9",
  "append ledger event",
  "idempotent",
  "pan routing",
];

async function expectNoTechnicalTerms(page: Page): Promise<void> {
  const text = (await page.locator("main").textContent())?.toLowerCase() ?? "";
  for (const term of FORBIDDEN_TERMS) {
    expect(text, `main screen should not show "${term}"`).not.toContain(term);
  }
}

function primaryNav(page: Page) {
  return page.getByRole("navigation", { name: "Primary" });
}

async function goTab(page: Page, label: string): Promise<void> {
  await primaryNav(page).getByRole("button", { name: label }).click();
}

async function expectSampleBanner(page: Page): Promise<Locator> {
  const banner = page.getByRole("status", { name: "Sample data" });
  await expect(banner).toBeVisible();
  await expect(banner.getByRole("button", { name: "Leave", exact: true })).toBeVisible();
  return banner;
}

let emptyServer: AppServer;
let onePanServer: AppServer;
let twoPanServer: AppServer;

test.beforeAll(async () => {
  emptyServer = await startServer({ dataset: "empty" });
  onePanServer = await startServer({ dataset: "one_pan" });
  twoPanServer = await startServer({ dataset: "two_pan" });
});

test.afterAll(async () => {
  for (const server of [emptyServer, onePanServer, twoPanServer]) {
    if (!server) continue;
    try {
      server.assertNoOutside("during the shared browser servers");
    } finally {
      await disposeServer(server);
    }
  }
});

test("empty database: every page has a useful neutral empty state", async ({ page }) => {
  await signInWithCreateSession(emptyServer, page.context());
  await page.goto(emptyServer.url);

  // First screen offers the two documented choices and recommends the detailed CAS.
  await expect(
    page.getByRole("heading", { name: "Start with your statements, or explore sample data" })
  ).toBeVisible();
  await expect(page.getByRole("button", { name: "Import statements" }).first()).toBeVisible();
  await expect(page.getByRole("button", { name: "Explore with sample data" })).toBeVisible();
  await expect(page.getByText(/detailed Consolidated Account Statement/)).toBeVisible();
  await expect(page.getByText(/A summary CAS shows only today/)).toBeVisible();
  await expect(page.getByText(/Statements → CAS - CAMS\+KFintech/)).toBeVisible();
  await expectNoTechnicalTerms(page);

  await goTab(page, "Holdings");
  await expect(page.getByText(/No holdings yet/).first()).toBeVisible();
  await page.getByRole("button", { name: /Open lots \(0\)/ }).click();
  await expect(page.getByText(/No open lots yet/).first()).toBeVisible();
  await page.getByRole("button", { name: /Ledger events \(0\)/ }).click();
  await expect(page.getByText(/No transactions yet/).first()).toBeVisible();
  await expectNoTechnicalTerms(page);

  await goTab(page, "Data Health");
  await expect(page.getByRole("heading", { name: "Nothing to check yet" })).toBeVisible();
  await expect(page.getByText(/Nothing to check yet|There are no holdings or sales/).first()).toBeVisible();
  await expectNoTechnicalTerms(page);

  await goTab(page, "Overlap & Risk");
  await expect(page.getByRole("heading", { name: "Nothing to look through yet" })).toBeVisible();
  await expect(page.getByText(/this page will show which companies/)).toBeVisible();
  await expectNoTechnicalTerms(page);

  await goTab(page, "Inbox & Sync");
  await expect(page.getByRole("heading", { name: "Inbox & Sync" })).toBeVisible();
  await page.getByRole("button", { name: /Import history \(0\)/ }).click();
  await expect(page.getByText(/No statements imported yet\./)).toBeVisible();
  await page.getByRole("button", { name: "Auto-sync & backups" }).click();
  await expect(page.getByText(/No sync or backup runs yet\./)).toBeVisible();
  await expectNoTechnicalTerms(page);

  await goTab(page, "Reconcile");
  await expect(
    page.getByRole("heading", { name: "Reconcile statements vs computed ledger" })
  ).toBeVisible();
  const nothingChecked = page.getByText("Nothing checked yet").first();
  await expect(nothingChecked).toBeVisible();
  await expect(nothingChecked).toHaveClass(/cv-ink-muted/);
  await expect(page.getByText("All statements match")).toHaveCount(0);
  await expect(page.getByText(/Statement closing balances will be compared here/)).toBeVisible();
  await expectNoTechnicalTerms(page);

  await goTab(page, "Tax & Income");
  await expect(page.getByRole("heading", { name: "No family members yet" })).toBeVisible();
  await expect(page.getByText(/This page shows realized gains/)).toBeVisible();
  await page.getByRole("button", { name: "Tax harvesting" }).click();
  await expect(page.getByRole("heading", { name: "No family members yet" })).toBeVisible();
  await page.getByRole("button", { name: /Dividends & Interest/ }).click();
  await expect(page.getByRole("heading", { name: "No dividends or interest yet" })).toBeVisible();
  await expectNoTechnicalTerms(page);

  await goTab(page, "Settings");
  await expect(page.getByRole("button", { name: "Family & PANs" })).toBeVisible();
  // The tab label is on a button, not a heading; the family empty states are in both tables.
  await expect(page.getByText(/No family members yet\./)).toBeVisible();
  await expect(page.getByText(/No accounts or folios yet\./)).toBeVisible();
  await page.getByRole("button", { name: "Security & Secrets" }).click();
  await expect(page.getByText(/No passkeys registered yet\./)).toBeVisible();
  await page.getByRole("button", { name: "MCP & AI Agents" }).click();
  await expect(page.getByText(/No MCP tokens issued yet\./)).toBeVisible();
  await expectNoTechnicalTerms(page);
});

test("one PAN: every page loads and Tax selects the only person automatically", async ({ page }) => {
  await signInWithCreateSession(onePanServer, page.context());
  await page.goto(onePanServer.url);
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
  // The family view stays available where it exists.
  const scope = page.getByLabel("PAN scope");
  await expect(scope).toHaveValue("");
  await expect(scope.locator("option", { hasText: "Family (All PANs)" })).toHaveCount(1);
  await expect(scope.locator("option", { hasText: ONE_PAN.pan.slice(-4) })).toHaveCount(1);
  await expect(page.getByText("Invested Capital")).toBeVisible();
  await expectNoTechnicalTerms(page);

  await goTab(page, "Holdings");
  const row = page.getByRole("row", { name: new RegExp(ONE_PAN.name) });
  await expect(row).toBeVisible();
  await expect(row).toContainText("5.00");
  await page.getByRole("button", { name: /Open lots \(/ }).click();
  await expect(page.getByText(ONE_PAN.name).first()).toBeVisible();
  await page.getByRole("button", { name: /Ledger events \(/ }).click();
  await expect(page.getByRole("row", { name: new RegExp(ONE_PAN.buyDate) })).toBeVisible();
  await expectNoTechnicalTerms(page);

  await goTab(page, "Data Health");
  await expect(page.getByRole("heading", { name: "Data Health" }).first()).toBeVisible();
  await expectNoTechnicalTerms(page);

  await goTab(page, "Overlap & Risk");
  await expect(
    page.getByRole("heading", { name: "Look-through, Overlap & Plan Audit" })
  ).toBeVisible();
  await expect(page.getByRole("heading", { name: "Nothing to look through yet" })).toHaveCount(0);
  await expectNoTechnicalTerms(page);

  await goTab(page, "Inbox & Sync");
  await expect(page.getByRole("heading", { name: "Inbox & Sync" })).toBeVisible();
  await page.getByRole("button", { name: /Import history \(1\)/ }).click();
  await expect(page.getByRole("row", { name: /one-pan\.csv/ })).toBeVisible();
  await expectNoTechnicalTerms(page);

  await goTab(page, "Reconcile");
  await expect(
    page.getByRole("heading", { name: "Reconcile statements vs computed ledger" })
  ).toBeVisible();
  expect((await page.locator("main").textContent())?.toLowerCase()).not.toContain("dpc9");

  await goTab(page, "Tax & Income");
  await expect(page.getByRole("heading", { name: "Tax & Schedule 112A" })).toBeVisible();
  await expect(page.getByText("Select a Family Member (PAN)")).toHaveCount(0);
  await page.getByLabel("Financial Year").selectOption("2025-26");
  const saleRow = page.getByRole("row", { name: new RegExp(ONE_PAN.name) });
  await expect(saleRow).toBeVisible();
  await expect(page.getByLabel("PAN scope")).not.toHaveValue("");
  await expectNoTechnicalTerms(page);
  // The asset-type filter says there are no disposals of that type, not for the whole PAN.
  await page.getByRole("button", { name: "Fixed/Gold", exact: true }).first().click();
  await expect(
    page.getByText(`No disposals of this asset type in FY 2025-26.`)
  ).toBeVisible();
  await page.getByRole("button", { name: "All", exact: true }).first().click();

  await goTab(page, "Settings");
  await expect(page.getByRole("button", { name: "Family & PANs" })).toBeVisible();
  await expect(page.getByRole("cell", { name: new RegExp(ONE_PAN.account) })).toBeVisible();
});

test("two PANs: every page loads and Tax keeps the family picker", async ({ page }) => {
  await signInWithCreateSession(twoPanServer, page.context());
  await page.goto(twoPanServer.url);
  const scope = page.getByLabel("PAN scope");
  await expect(scope).toHaveValue("");
  await expect(scope.locator("option")).toHaveCount(3);
  await expect(page.getByText("Invested Capital")).toBeVisible();
  await expectNoTechnicalTerms(page);

  await goTab(page, "Holdings");
  await expect(page.getByRole("row").filter({ hasText: /HDFCBANK|HDFC Bank/ }).first()).toBeVisible();
  await expectNoTechnicalTerms(page);

  await goTab(page, "Data Health");
  await expect(page.getByRole("heading", { name: "Data Health" }).first()).toBeVisible();
  await expectNoTechnicalTerms(page);

  await goTab(page, "Overlap & Risk");
  await expect(
    page.getByRole("heading", { name: "Look-through, Overlap & Plan Audit" })
  ).toBeVisible();
  await expect(page.getByRole("heading", { name: "Nothing to look through yet" })).toHaveCount(0);
  await expectNoTechnicalTerms(page);

  await goTab(page, "Inbox & Sync");
  await expect(page.getByRole("heading", { name: "Inbox & Sync" })).toBeVisible();
  await page.getByRole("button", { name: /Import history \(/ }).click();
  await expect(page.getByRole("row", { name: /cams_kfintech_family_cas\.pdf/ })).toBeVisible();
  await expectNoTechnicalTerms(page);

  await goTab(page, "Reconcile");
  await expect(
    page.getByRole("heading", { name: "Reconcile statements vs computed ledger" })
  ).toBeVisible();
  await expect(page.getByText("Nothing checked yet")).toHaveCount(0);
  await expectNoTechnicalTerms(page);

  await goTab(page, "Tax & Income");
  await expect(page.getByRole("heading", { name: "Select a Family Member (PAN)" })).toBeVisible();
  const pickerButtons = page.locator("main button").filter({ hasText: /View FY .* tax worksheet/ });
  await expect(pickerButtons).toHaveCount(2);
  await pickerButtons.first().click();
  await expect(page.getByRole("heading", { name: "Tax & Schedule 112A" })).toBeVisible();
  await page.getByLabel("Financial Year").selectOption("2025-26");
  await expect(page.getByText(/Est\. CG Tax \(all capital gains\)/)).toBeVisible();
  await expectNoTechnicalTerms(page);

  await goTab(page, "Settings");
  await expect(page.getByRole("button", { name: "Family & PANs" })).toBeVisible();
  await expect(page.getByRole("cell", { name: "Aarav (Primary)", exact: true })).toBeVisible();
  await expect(page.getByRole("cell", { name: "Meera (Spouse)", exact: true })).toBeVisible();
});

test("sample mode is separate, labelled on every page, opens in two tabs and leaves in one click", async ({
  page,
  context,
}) => {
  await signInWithCreateSession(emptyServer, page.context());
  await page.goto(emptyServer.url);
  await expect(
    page.getByRole("heading", { name: "Start with your statements, or explore sample data" })
  ).toBeVisible();
  const realPansBefore = emptyServer.runCli(["pans"]);
  expect(realPansBefore).toContain("No PANs yet");

  await page.getByRole("button", { name: "Explore with sample data" }).click();
  await expectSampleBanner(page);
  await expect(page.getByText("Invested Capital")).toBeVisible();
  await expectNoTechnicalTerms(page);
  const syncFeeds = page.getByRole("button", { name: "Sync Free Feeds" });
  await expect(syncFeeds).toBeDisabled();
  await expect(syncFeeds).toHaveAttribute("title", "Not available with sample data");

  // The same sign-in keeps working and the real installation still has no PANs.
  expect(emptyServer.runCli(["pans"])).toContain("No PANs yet");
  expect(emptyServer.runCli(["--sample", "pans"])).not.toContain("No PANs yet");
  expect(fs.existsSync(path.join(emptyServer.temp.root, "data", "sample", "chavanni.db"))).toBe(true);

  const pages: Array<[string, RegExp]> = [
    ["Holdings", /Positions \(/],
    ["Data Health", /Data Health/],
    ["Overlap & Risk", /Look-through, Overlap & Plan Audit/],
    ["Inbox & Sync", /Inbox & Sync/],
    ["Reconcile", /Reconcile statements vs computed ledger/],
    ["Tax & Income", /Tax & Income|Tax & Schedule 112A/],
    ["Settings", /Family & PANs/],
    ["Overview", /Invested Capital/],
  ];
  for (const [button, text] of pages) {
    await goTab(page, button);
    await expect(page.getByText(text).first()).toBeVisible();
    await expectSampleBanner(page);
    await expect(page.getByText(/No holdings yet\.|Nothing to check yet|Nothing to look through yet|No statements checked yet/)).toHaveCount(0);
    await expectNoTechnicalTerms(page);
  }

  // A second tab follows the same mode and returns to real data when the first leaves.
  const second = await context.newPage();
  await second.goto(emptyServer.url);
  await expectSampleBanner(second);
  await expect(second.getByText("Invested Capital")).toBeVisible();

  await page.getByRole("button", { name: "Leave", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: "Start with your statements, or explore sample data" })
  ).toBeVisible();
  await expect(page.getByRole("status", { name: "Sample data" })).toHaveCount(0);
  await second.bringToFront();
  await second.evaluate(() => window.dispatchEvent(new Event("focus")));
  await expect(
    second.getByRole("heading", { name: "Start with your statements, or explore sample data" })
  ).toBeVisible({ timeout: 15_000 });
  await expect(second.getByRole("status", { name: "Sample data" })).toHaveCount(0);
  expect(fs.existsSync(path.join(emptyServer.temp.root, "data", "sample"))).toBe(false);
  expect(emptyServer.runCli(["pans"])).toContain("No PANs yet");
  await second.close();

  emptyServer.assertNoOutside("during sample mode");
});
