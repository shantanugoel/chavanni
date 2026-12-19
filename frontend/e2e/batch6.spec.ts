import type { Page } from "@playwright/test";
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
    server.assertNoOutside("during batch 6 browser tests");
  } finally {
    await disposeServer(server);
  }
});

async function openApp(page: Page, path: string): Promise<void> {
  await signInWithCreateSession(server, page.context());
  await page.goto(`${server.url}${path}`);
}

test("at 390px every holding gain stays inside its card", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await openApp(page, "/holdings");
  const cards = page.getByTestId("holdings-cards").locator("article");
  await expect(cards.first()).toBeVisible();
  const count = await cards.count();
  for (let i = 0; i < count; i += 1) {
    const card = cards.nth(i);
    const result = await card.evaluate((el) => {
      const box = el.getBoundingClientRect();
      const offenders = Array.from(el.querySelectorAll("*"))
        .map((node) => {
          const r = node.getBoundingClientRect();
          return {
            text: (node.textContent || "").trim().slice(0, 60),
            tag: node.tagName,
            left: r.left,
            right: r.right,
          };
        })
        .filter((r) => r.right > box.right + 1 || r.left < box.left - 1);
      return { offenders, text: (el.textContent || "").trim().slice(0, 80) };
    });
    expect(result.offenders, JSON.stringify(result)).toEqual([]);
  }
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth
  );
  expect(overflow).toBeLessThanOrEqual(1);
});

test("the corporate action button names the whole form", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await openApp(page, "/holdings");
  await page
    .getByTestId("holdings-cards")
    .getByRole("button", { name: "View details for HDFC Bank Ltd" })
    .click();
  const panel = page.getByRole("complementary", { name: "HDFC Bank Ltd" });
  await expect(panel).toBeVisible();
  await expect(panel.getByRole("button", { name: "Add corporate action" })).toBeVisible();
  await panel.getByRole("button", { name: "Add corporate action" }).click();
  await panel.getByLabel("What happened").selectOption("ISIN_CHANGE");
  await panel.getByLabel("New ISIN").fill("INE999A01019");
  await expect(panel.getByText("Old ISIN", { exact: true })).toBeVisible();
  await expect(panel.getByText("New ISIN", { exact: true }).last()).toBeVisible();
});

test("note 9: the HDFC Bank panel summary gain fits inside its box at 390px", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await openApp(page, "/holdings");
  await page
    .getByTestId("holdings-cards")
    .getByRole("button", { name: "View details for HDFC Bank Ltd" })
    .click();
  const panel = page.getByRole("complementary", { name: "HDFC Bank Ltd" });
  await expect(panel).toBeVisible();
  const summary = panel.locator("div.grid.grid-cols-2").filter({ hasText: "Unrealized P&L" }).first();
  await expect(summary).toBeVisible();
  const result = await summary.evaluate((el) => {
    const box = el.getBoundingClientRect();
    const offenders = Array.from(el.querySelectorAll("*"))
      .map((node) => {
        const r = node.getBoundingClientRect();
        return { tag: node.tagName, text: (node.textContent || "").trim().slice(0, 50), right: r.right };
      })
      .filter((r) => r.right > box.right + 1);
    return { offenders, boxRight: box.right, scrollWidth: el.scrollWidth, clientWidth: el.clientWidth };
  });
  expect(result.offenders, JSON.stringify(result)).toEqual([]);
  expect(result.scrollWidth).toBeLessThanOrEqual(result.clientWidth + 1);
});

test("B3: typing and choosing in the matching form keeps text and focus", async ({ page }) => {
  await openApp(page, "/inbox");
  await expect(page.getByRole("heading", { name: "Inbox & Sync" })).toBeVisible();
  const name = "b3-typing.csv";
  const csv = [
    "Trade Date,Type,Stock Name,Ticker,Qty,Rate,Amount",
    "05/06/2026,Purchase,Chavanni E2E Holding Ltd,CHVNE2E,1,100.00,100.00",
    "",
  ].join("\n");
  await page.locator('input[type="file"]').setInputFiles({
    name,
    mimeType: "text/csv",
    buffer: Buffer.from(csv),
  });
  await page.getByRole("button", { name: "Preview diff" }).click();
  await page.getByRole("button", { name: "Match the columns yourself" }).click();
  const panel = page.getByRole("region", { name: "Match the columns yourself" });
  await expect(panel).toBeVisible();
  const account = page.getByLabel("Account name");
  await account.focus();
  await page.keyboard.type("Father", { delay: 10 });
  // Wait past the 350 ms debounce so the plan request is in flight while typing continues.
  await page.waitForTimeout(420);
  await page.keyboard.type(" Demat 2", { delay: 10 });
  await expect(account).toHaveValue("Father Demat 2");
  await expect(account).toBeFocused();

  const kind = page.getByLabel("What kind of holdings are in this file?");
  await kind.focus();
  const planResponse = page.waitForResponse(
    (res) => res.url().includes("/api/imports/mapping/plan") && res.request().method() === "POST"
  );
  await page.keyboard.press("ArrowDown");
  await expect(kind).toHaveValue("shares_etf");
  await planResponse;
  await expect(kind).toBeFocused();
});

test("B1/B2: preview controls are locked while a two-file answer is pending, and a failed answer blocks Commit", async ({ page }) => {
  await openApp(page, "/inbox");
  await expect(page.getByRole("heading", { name: "Inbox & Sync" })).toBeVisible();
  let delayNext = false;
  let failNext = false;
  await page.route("**/api/imports/preview", async (route) => {
    if (failNext) {
      failNext = false;
      await route.fulfill({
        status: 502,
        contentType: "application/json",
        body: JSON.stringify({ detail: "Request failed (test)" }),
      });
      return;
    }
    if (delayNext) {
      delayNext = false;
      await new Promise((resolve) => setTimeout(resolve, 900));
    }
    await route.continue();
  });

  const unknownCsv = [
    "Trade Date,Type,Stock Name,Ticker,Qty,Rate,Amount",
    "05/06/2026,Purchase,Chavanni E2E Holding Ltd,CHVNE2E,1,100.00,100.00",
    "",
  ].join("\n");
  const header = "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees";
  const panCsv = [
    header,
    `B1-ACC,QQQQQ1111Q,equity,,CHVNE2E,Chavanni E2E Holding Ltd,BUY,2026-06-05,3,100.00,300.00,0`,
    "",
  ].join("\n");
  await page.locator('input[type="file"]').setInputFiles([
    { name: "b1-mapped.csv", mimeType: "text/csv", buffer: Buffer.from(unknownCsv) },
    { name: "b2-pan.csv", mimeType: "text/csv", buffer: Buffer.from(panCsv) },
  ]);
  await page.getByRole("button", { name: "Preview 2 files" }).click();
  await expect(page.getByRole("heading", { name: "Batch diff preview: 2 files" })).toBeVisible();

  // Map the first file so it has a preview and a "Change the column matching" button.
  const mappedCard = page.locator("div.border.rounded-\\[8px\\]").filter({ hasText: "b1-mapped.csv" }).first();
  await mappedCard.getByRole("button", { name: "Match the columns yourself" }).click();
  const panel = page.getByRole("region", { name: "Match the columns yourself" });
  await expect(panel).toBeVisible();
  await panel.getByLabel("Account name").fill("B1-Mapped-Account");
  await panel.getByLabel("What kind of holdings are in this file?").selectOption("shares_etf");
  await panel.getByLabel("Date order").selectOption("dmy");
  await panel.getByRole("button", { name: "Continue to preview" }).click();
  await expect(page.getByRole("button", { name: "Change the column matching" })).toBeVisible();

  // Open the matching panel again; it will stay open while the other file's slow answer runs.
  await page.getByRole("button", { name: "Change the column matching" }).click();
  const reopened = page.getByRole("region", { name: "Match the columns yourself" });
  await expect(reopened).toBeVisible();
  const continueButton = reopened.getByRole("button", { name: "Continue to preview" });
  await expect(continueButton).toBeEnabled();

  // Change the PAN on the second file, and make its re-preview slow.
  const panInput = page.getByLabel(/PAN for .*B1-ACC/);
  await expect(panInput).toBeVisible();
  await panInput.fill("ZZZZZ9999Z");
  delayNext = true;
  const slowRequest = page.waitForRequest(
    (req) => req.url().includes("/api/imports/preview") && req.method() === "POST"
  );
  await panInput.blur();
  await slowRequest;
  // While the slow answer runs, Continue and Commit are locked / say there is nothing to commit.
  await expect(continueButton).toBeDisabled();
  const blockedCommit = page.getByRole("button", { name: "Nothing to commit yet" });
  await expect(blockedCommit).toBeVisible();
  await expect(blockedCommit).toBeDisabled();
  // The slow answer finishes and both previews now carry the same state number.
  await expect(continueButton).toBeEnabled({ timeout: 10_000 });

  // A failed matching preview keeps the card but makes the old preview not committable.
  await reopened.getByLabel("Account name").fill("B1-Mapped-Account-2");
  await expect(continueButton).toBeEnabled();
  failNext = true;
  await continueButton.click();
  await expect(reopened.getByRole("alert")).toContainText("Request failed (test)");
  const failedCommit = page.getByRole("button", { name: "Nothing to commit yet" });
  await expect(failedCommit).toBeVisible();
  await expect(failedCommit).toBeDisabled();
  await page.unroute("**/api/imports/preview");
});
