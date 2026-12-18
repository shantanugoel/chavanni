import type { Page } from "@playwright/test";
import { expect, signInWithCreateSession, test } from "./fixtures";

const CSV = [
  "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees",
  "ZERODHA-E2E,ABCDE1234F,equity,,CHVNE2E,Chavanni E2E Test Ltd,BUY,2025-04-10,5,100.00,500.00,0",
  "",
].join("\n");

async function uploadCsv(page: Page, name = "chavanni-e2e.csv") {
  await page.locator('input[type="file"]').setInputFiles({
    name,
    mimeType: "text/csv",
    buffer: Buffer.from(CSV),
  });
  await expect(page.getByText(name)).toBeVisible();
  await page.getByRole("button", { name: "Preview diff" }).click();
  await expect(page.getByRole("heading", { name: `Diff preview: ${name}` })).toBeVisible();
  await expect(page.getByText("+1 new", { exact: true }).first()).toBeVisible();
  await page.getByRole("button", { name: /Commit 1 transaction/ }).click();
  await expect(page.getByText(/Committed 1 file: 1 transaction inserted/)).toBeVisible();
}

test("signs in with a CLI session and shows Overview", async ({ page, appServer }) => {
  await signInWithCreateSession(appServer, page.context());
  await page.goto(appServer.url);
  await expect(page.getByText("Invested Capital")).toBeVisible();
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
  expect(page.url()).not.toMatch(/[A-Za-z]{5}\d{4}[A-Za-z]/);
});

test("imports a statement after preview and shows it in import history", async ({
  page,
  appServer,
}) => {
  await signInWithCreateSession(appServer, page.context());
  await page.goto(`${appServer.url}/inbox`);
  await expect(page.getByRole("button", { name: "Import statement" })).toBeVisible();
  await uploadCsv(page);
  await page.getByRole("button", { name: /Import history/ }).click();
  const row = page.getByRole("row", { name: /chavanni-e2e\.csv/ });
  await expect(row).toBeVisible();
  await expect(row).toContainText("committed");
});

test("undoes an import", async ({ page, appServer }) => {
  await signInWithCreateSession(appServer, page.context());
  await page.goto(`${appServer.url}/inbox`);
  await uploadCsv(page);
  await page.getByRole("button", { name: /Import history/ }).click();
  const row = page.getByRole("row", { name: /chavanni-e2e\.csv/ });
  await expect(row).toContainText("committed");
  await row.getByRole("button", { name: "Reverse" }).click();
  await row.getByRole("button", { name: "Reverse import" }).click();
  await expect(row).toContainText("reversed");
});

test("shows the tax worksheet for one PAN", async ({ page, appServer }) => {
  await signInWithCreateSession(appServer, page.context());
  await page.goto(`${appServer.url}/tax`);
  await expect(page.getByRole("heading", { name: /Select a Family Member/ })).toBeVisible();
  await page.getByRole("button", { name: /Aarav \(Primary\)/ }).click();
  await expect(page.getByRole("link", { name: "Export Schedule 112A CSV" })).toBeVisible();
  await expect(page.getByRole("button", { name: /Realized gains \(/ })).toBeVisible();
  await expect(page.getByText("Est. CG Tax (112A+111A+112)")).toBeVisible();
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
  expect(page.url()).not.toMatch(/[A-Za-z]{5}\d{4}[A-Za-z]/);
});

test.describe("phone width", () => {
  test.use({ viewport: { width: 390, height: 844 } });

  test("shows Overview at phone width", async ({ page, appServer }) => {
    await signInWithCreateSession(appServer, page.context());
    await page.goto(appServer.url);
    await expect(page.getByText("Invested Capital")).toBeVisible();
    await expect(page.getByText("Unrealized P&L")).toBeVisible();
    await expect(
      page.getByRole("navigation", { name: "Mobile navigation" })
    ).toBeVisible();
    await expect(
      page.locator('[role="img"][aria-label*="Chart comparing portfolio performance"] svg')
    ).toBeVisible();
  });
});

test("registers a passkey, signs in with it and recovers with the recovery key", async ({
  page,
  appServer,
}) => {
  const client = await page.context().newCDPSession(page);
  await client.send("WebAuthn.enable");
  const virtualAuthenticator = {
    protocol: "ctap2",
    transport: "internal",
    hasResidentKey: true,
    hasUserVerification: true,
    isUserVerified: true,
    automaticPresenceSimulation: true,
  };
  const { authenticatorId } = await client.send("WebAuthn.addVirtualAuthenticator", {
    options: virtualAuthenticator,
  });

  const bootstrapToken = appServer.createBootstrapToken();
  await page.goto(appServer.url);
  await expect(
    page.getByRole("heading", { name: "Create your owner passkey" })
  ).toBeVisible();
  await page.getByLabel(/Paste bootstrap token/).fill(bootstrapToken);
  await page.getByRole("button", { name: "Register passkey" }).click();
  await expect(page.getByText("Passkey registered. Save your recovery key.")).toBeVisible();
  const keyLocator = page.getByText(
    /^[A-Z2-7]{4}(?:-[A-Z2-7]{4}){5}-[A-Z2-7]{2}$/
  );
  const recoveryKey = (await keyLocator.textContent())?.trim() ?? "";
  expect(recoveryKey).toMatch(/^[A-Z2-7]{4}(?:-[A-Z2-7]{4}){5}-[A-Z2-7]{2}$/);
  await page
    .getByRole("checkbox", { name: /I have saved this recovery key/ })
    .check();
  await page.getByRole("button", { name: "Continue to Ledger Workbench" }).click();
  await expect(page.getByText("Invested Capital")).toBeVisible();

  // Use the registered passkey to sign in again.
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByRole("heading", { name: "Unlock your ledger" })).toBeVisible();
  await page.getByRole("button", { name: "Sign in with passkey" }).click();
  await expect(page.getByText("Invested Capital")).toBeVisible();

  // Recover with the one-time key and register a replacement passkey.
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(
    page.getByRole("button", { name: "Use 128-bit recovery key" })
  ).toBeVisible();
  await page.getByRole("button", { name: "Use 128-bit recovery key" }).click();
  await expect(page.getByRole("heading", { name: "Recover access" })).toBeVisible();
  await page.getByLabel("Recovery key").fill(recoveryKey);
  await page.getByRole("button", { name: "Verify recovery key" }).click();
  await expect(
    page.getByRole("heading", { name: "Register replacement passkey" })
  ).toBeVisible();
  // The lost device's passkey is gone; register the replacement on a fresh authenticator.
  await client.send("WebAuthn.removeVirtualAuthenticator", { authenticatorId });
  await client.send("WebAuthn.addVirtualAuthenticator", { options: virtualAuthenticator });
  await page.getByRole("button", { name: "Register passkey" }).click();
  await expect(page.getByText("Invested Capital")).toBeVisible();
});

test("loads pages and ECharts only when needed", async ({ page, appServer }) => {
  await signInWithCreateSession(appServer, page.context());
  const requested: string[] = [];
  page.on("request", (request) => {
    if (request.url().includes("/assets/") && request.url().endsWith(".js")) {
      requested.push(new URL(request.url()).pathname);
    }
  });

  await page.goto(`${appServer.url}/reconcile`);
  await expect(
    page.getByRole("heading", { name: "Reconcile statements vs computed ledger" })
  ).toBeVisible();
  expect(requested.some((path) => path.includes("/ReconcilePage-"))).toBe(true);
  expect(requested.some((path) => path.includes("/OverviewPage-"))).toBe(false);
  expect(requested.some((path) => path.includes("/echarts-"))).toBe(false);

  const echartsResponse = page.waitForResponse(
    (res) => res.url().includes("/assets/echarts-") && res.status() === 200
  );
  await page
    .getByRole("navigation", { name: "Primary" })
    .getByRole("button", { name: "Overview" })
    .click();
  await echartsResponse;
  await expect(page.getByText("Invested Capital")).toBeVisible();
  expect(requested.some((path) => path.includes("/OverviewPage-"))).toBe(true);
  expect(requested.some((path) => path.includes("/echarts-"))).toBe(true);
});

test("loads every page from the navigation", async ({ page, appServer }) => {
  await signInWithCreateSession(appServer, page.context());
  await page.goto(appServer.url);
  await expect(page.getByText("Invested Capital")).toBeVisible();
  const nav = page.getByRole("navigation", { name: "Primary" });
  const pages: Array<[string, string]> = [
    ["Holdings", "Positions ("],
    ["Data Health", "Data Health"],
    ["Inbox & Sync", "Inbox & Sync"],
    ["Tax & Income", "Tax & Schedule 112A"],
    ["Reconcile", "Reconcile statements vs computed ledger"],
    ["Overlap & Risk", "Look-through, Overlap & Plan Audit"],
    ["Settings", "Family & PANs"],
    ["Overview", "Invested Capital"],
  ];
  for (const [button, text] of pages) {
    await nav.getByRole("button", { name: button }).click();
    await expect(page.getByText(text).first()).toBeVisible();
  }
});

test("shows a reload message when a page chunk cannot be loaded", async ({
  page,
  appServer,
}) => {
  await signInWithCreateSession(appServer, page.context());
  await page.goto(appServer.url);
  await expect(page.getByText("Invested Capital")).toBeVisible();

  await page.route("**/assets/*.js", (route) =>
    route.fulfill({ status: 404, contentType: "text/plain", body: "Not found" })
  );
  await page
    .getByRole("navigation", { name: "Primary" })
    .getByRole("button", { name: "Holdings" })
    .click();
  const alert = page.getByRole("alert").filter({ hasText: "This page could not be loaded" });
  await expect(alert).toBeVisible();
  await expect(alert.getByRole("button", { name: "Reload page" })).toBeVisible();

  await page.unroute("**/assets/*.js");
  await alert.getByRole("button", { name: "Reload page" }).click();
  await expect(page.getByRole("button", { name: /Positions \(/ })).toBeVisible();
});
