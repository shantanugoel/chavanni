import type { Page } from "@playwright/test";
import {
  disposeServer,
  expect,
  signInWithCreateSession,
  startServer,
  test,
  type AppServer,
} from "./fixtures";
import { HOLDING } from "./testData";

let server: AppServer;

test.beforeAll(async () => {
  server = await startServer({ dataset: "default" });
});

test.afterAll(async () => {
  if (!server) return;
  try {
    server.assertNoOutside("during app-test browser checks");
  } finally {
    await disposeServer(server);
  }
});

async function open(page: Page, path: string): Promise<void> {
  await signInWithCreateSession(server, page.context());
  await page.goto(`${server.url}${path}`);
}

async function waitForPageReady(page: Page, path: string): Promise<void> {
  if (path === "/overview") {
    await expect(page.getByText("Invested Capital")).toBeVisible();
    await expect(page.getByText("Unrealized P&L").first()).toBeVisible();
    await expect(page.getByText("Portfolio TWR", { exact: true }).first()).toBeVisible();
  } else if (path === "/holdings") {
    await expect(page.getByRole("tab", { name: /Positions \([1-9]\d*\)/ })).toBeVisible();
    await expect(page.getByRole("tab", { name: /Open lots \(\d+\)/ })).toBeVisible();
  } else if (path === "/overlap") {
    await expect(
      page.getByRole("heading", { name: "Look-through", exact: true })
    ).toBeVisible();
    await expect(page.getByText("Look-through coverage", { exact: true })).toBeVisible();
    await expect(page.getByText("Covered Value", { exact: true })).toBeVisible();
    await expect(page.getByText("Effective Stocks (1 / Σw²)")).toBeVisible();
  } else if (path === "/tax") {
    await expect(page.getByRole("heading", { name: "Tax & Schedule 112A" })).toBeVisible();
    const picker = page.locator("main button").filter({ hasText: /View FY .* tax worksheet/ });
    if ((await picker.count()) > 0) {
      await picker.first().click();
    }
    await expect(page.getByLabel("Financial Year")).toBeVisible();
    await expect(page.getByText("Exemption left:").first()).toBeVisible();
    await expect(page.getByText(/Estimate, not tax advice\./)).toBeVisible();
  }
  await page.waitForLoadState("networkidle");
  await expect(page.locator("main")).not.toContainText(
    "Calculating directly from your local ledger."
  );
}

async function markControls(page: Page): Promise<number> {
  return await page.evaluate(() => {
    const sel =
      'a[href],button:not([disabled]),input:not([disabled]),select:not([disabled]),textarea:not([disabled]),[tabindex]:not([tabindex="-1"])';
    document.querySelectorAll("[data-tab-order]").forEach((el) => el.removeAttribute("data-tab-order"));
    const visible = (el: HTMLElement) => {
      if (el.closest(".sr-only") || el.closest('[role="tooltip"]')) return false;
      // Tab stops once in a row of tabs or segments; the arrow keys move inside it.
      if (el.tabIndex < 0 && el.closest('[role="tablist"], [role="group"], [role="radiogroup"]')) return false;
      const r = el.getBoundingClientRect();
      const s = getComputedStyle(el);
      return r.width > 0 && r.height > 0 && s.display !== "none" && s.visibility !== "hidden";
    };
    const els = Array.from(document.querySelectorAll<HTMLElement>(sel)).filter(visible);
    els.forEach((el, i) => el.setAttribute("data-tab-order", String(i)));
    return els.length;
  });
}

for (const path of ["/overview", "/holdings", "/overlap", "/tax"] as const) {
  test(`Tab goes past every Explain link and reaches the last control on ${path}`, async ({ page }) => {
    test.setTimeout(180_000);
    await page.setViewportSize({ width: 1280, height: 900 });
    // Delay this page's data so the test proves it waits for data, not only for the static heading.
    const delayedData =
      path === "/overview"
        ? "**/api/overview*"
        : path === "/holdings"
        ? "**/api/holdings*"
        : path === "/overlap"
        ? "**/api/analytics/look-through*"
        : "**/api/gains*";
    await page.route(delayedData, async (route) => {
      await new Promise((resolve) => setTimeout(resolve, 700));
      await route.continue();
    });
    await open(page, path);
    await waitForPageReady(page, path);
    await page.waitForTimeout(200);
    const count = await markControls(page);
    expect(count).toBeGreaterThan(5);
    // Start from the first control so prior clicks (the tax person picker) do not shift the
    // browser's tab starting point.
    await page.evaluate(() => {
      const first = document.querySelector<HTMLElement>('[data-tab-order="0"]');
      first?.focus();
      (first as HTMLElement | null)?.blur();
      document.body.setAttribute("tabindex", "-1");
      document.body.focus();
      document.body.removeAttribute("tabindex");
    });

    let reachedLast = false;
    let explainLinks = 0;
    const seen = new Set<number>();
    for (let i = 0; i < count * 4 + 120; i += 1) {
      await page.keyboard.press("Tab");
      const info = await page.evaluate(() => {
        const el = document.activeElement as HTMLElement | null;
        const tip = el?.closest('[role="tooltip"]') ?? null;
        return {
          id: el?.getAttribute("data-tab-order") ?? null,
          aria: el?.getAttribute("aria-label") ?? "",
          inTip: !!tip,
          inTipLink: !!(tip && el?.tagName === "A"),
        };
      });
      if (info.inTip) {
        expect(info.inTipLink, `${path}: only the link inside a tooltip should take focus`).toBe(true);
        explainLinks += 1;
        // Shift+Tab goes back to the Explain button that opened it.
        await page.keyboard.press("Shift+Tab");
        const back = await page.evaluate(() => {
          const el = document.activeElement as HTMLElement | null;
          return {
            aria: el?.getAttribute("aria-label") ?? "",
            inTip: !!el?.closest('[role="tooltip"]'),
          };
        });
        expect(back.inTip).toBe(false);
        expect(back.aria.startsWith("Explain ")).toBe(true);
        // Forward Tab goes into the link again; the next Tab will go past it to the next control.
        await page.keyboard.press("Tab");
        const link = await page.evaluate(() => !!document.activeElement?.closest('[role="tooltip"] a[href]'));
        expect(link).toBe(true);
        continue;
      }
      if (info.id !== null) {
        seen.add(Number(info.id));
        if (Number(info.id) === count - 1) reachedLast = true;
      }
      if (reachedLast && explainLinks > 0) break;
    }
    if (path !== "/overlap") {
      expect(explainLinks, `${path}: visited an Explain link`).toBeGreaterThan(0);
    }
    expect(reachedLast, `${path}: reaches the last control`).toBe(true);
    expect(seen.size).toBeGreaterThan(count - 1);
  });
}

test("Commit is inactive while typing a PAN re-previews, then commits on a click", async ({ page }) => {
  test.setTimeout(120_000);
  await page.setViewportSize({ width: 1280, height: 900 });
  await open(page, "/inbox");
  await expect(page.getByRole("heading", { name: "Inbox" })).toBeVisible();
  let previewCalls = 0;
  await page.route("**/api/imports/preview", async (route) => {
    previewCalls += 1;
    if (previewCalls > 1) await new Promise((resolve) => setTimeout(resolve, 700));
    await route.continue();
  });
  const csv = [
    "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees",
    "E2E-NEW-ACCOUNT,QQQQQ1111Q,equity,INE009A01021,NEWCO,New First Click Ltd,BUY,2025-01-10,1,100,100,0",
    "",
  ].join("\n");
  await page.locator('input[type="file"]').setInputFiles({
    name: "first-click.csv",
    mimeType: "text/csv",
    buffer: Buffer.from(csv),
  });
  await page.getByRole("button", { name: "Preview diff" }).click();
  await expect(page.getByRole("heading", { name: "Diff preview: first-click.csv" })).toBeVisible();
  const panInput = page.getByLabel(/^PAN for /).first();
  await expect(panInput).toBeVisible();
  await panInput.focus();
  await page.keyboard.press("ControlOrMeta+a");
  await page.keyboard.type("QQQQQ1111Q");
  // Leaving the field starts the re-preview; Commit is disabled, says there is nothing to
  // commit yet and the page says why until the preview it would commit is current.
  await page.keyboard.press("Tab");
  await expect(page.getByText("Waiting for the preview to finish.")).toBeVisible();
  const blocked = page.getByRole("button", { name: "Waiting for preview…" });
  await expect(blocked).toBeDisabled();
  const commit = page.getByRole("button", { name: /Commit 1 transaction/ });
  await expect(commit).toBeEnabled();
  await commit.click();
  await expect(page.getByText(/Committed 1 file: 1 transaction inserted/)).toBeVisible();
  await page.unroute("**/api/imports/preview");
});

test("a tab opened while the server cannot be reached says so and Try again works", async ({ page }) => {
  test.setTimeout(120_000);
  await page.setViewportSize({ width: 1280, height: 900 });
  await open(page, "/overview");
  await expect(page.getByText("Invested Capital")).toBeVisible();
  await page.route("**/api/**", (route) => route.abort());
  await page.getByRole("navigation", { name: "Primary" }).getByRole("button", { name: "Holdings" }).click();
  await expect(page.getByRole("heading", { name: "Chavanni can't be reached" })).toBeVisible();
  const retry = page.getByRole("button", { name: "Try again" });
  await expect(retry).toBeVisible();
  await page.unroute("**/api/**");
  await retry.click();
  await expect(page.getByRole("tab", { name: /Positions \(/ })).toBeVisible();
});

test("Uncovered holdings fit at 390 px as cards, with the reason readable", async ({ page }) => {
  test.setTimeout(120_000);
  await page.setViewportSize({ width: 390, height: 844 });
  await open(page, "/overlap");
  await expect(
    page.getByRole("heading", { name: "Look-through", exact: true })
  ).toBeVisible();
  const section = page.locator("section").filter({ hasText: /Uncovered holdings \(/ }).first();
  await expect(section).toBeVisible();
  const cards = page.getByTestId("uncovered-holdings-cards");
  if ((await cards.count()) > 0) {
    await expect(cards.locator("article").first()).toBeVisible();
    const dims = await cards.locator("article").first().evaluate((el) => ({
      right: el.getBoundingClientRect().right,
      width: el.getBoundingClientRect().width,
      height: el.getBoundingClientRect().height,
    }));
    expect(dims.right).toBeLessThanOrEqual(390);
    expect(dims.height).toBeLessThan(190);
    const reasonBox = await cards.locator("article").first().locator(".leading-snug").first().boundingBox();
    expect(reasonBox).not.toBeNull();
    if (reasonBox) expect(reasonBox.width).toBeGreaterThan(150);
  }
});

async function addEntry(page: Page, entry: Record<string, string>): Promise<void> {
  // A new holding is otherwise looked up on an outside site for its price.
  server.runPython([
    "-c",
    "from chavanni.core.config import Config; from chavanni.core.db.connect import connect_rw; " +
      "from chavanni.core.settings import set_app_settings; " +
      "set_app_settings(connect_rw(Config.load().db_path), {'per_holding_lookups_enabled': 'false'})",
  ]);
  const res = await page.request.post(`${server.url}/api/manual-events`, {
    headers: { Origin: server.url },
    data: { pan: HOLDING.pan, trade_date: "2025-05-15", ...entry },
  });
  expect(res.ok(), await res.text()).toBeTruthy();
}

async function openHolding(page: Page, name: string) {
  await page.locator("table").getByText(name).first().click();
  const panel = page.getByRole("complementary", { name });
  await expect(panel).toBeVisible();
  return panel;
}

test("a vest keeps both share fields while they are retyped, and says why a save is refused", async ({
  page,
}) => {
  await signInWithCreateSession(server, page.context());
  await addEntry(page, {
    kind: "equity",
    currency: "USD",
    name: "Example Vest Corp",
    ticker: "EXVEST",
    account_institution: "Example Stock Plan",
    event_type: "RSU_VEST",
    quantity: "7",
    vested_shares: "10",
    withheld_shares: "3",
    price: "100",
    amount: "700",
  });
  await page.goto(`${server.url}/holdings`);
  const panel = await openHolding(page, "Example Vest Corp");
  await panel.getByRole("button", { name: /^Edit transaction / }).click();
  const vested = panel.getByLabel("Vested shares");
  const withheld = panel.getByLabel("Withheld shares");
  const save = panel.getByRole("button", { name: "Save changes" });

  await vested.fill("");
  await save.click();
  await expect(panel.getByText("Clear withheld_shares too.")).toBeVisible();

  await withheld.fill("");
  await expect(vested).toBeVisible();
  await expect(withheld).toBeVisible();
  await vested.fill("10");
  await save.click();
  await expect(panel.getByText(/minus withheld_shares \(0\)/)).toBeVisible();

  await vested.fill("7");
  await save.click();
  await expect(save).toHaveCount(0);
  await expect(panel.getByText("(3 withheld)")).toHaveCount(0);
});

test("an Indian stock and fund with no price take one typed by hand", async ({ page }) => {
  await signInWithCreateSession(server, page.context());
  const unpriced = [
    { kind: "equity", name: "Example Unpriced Ltd", ticker: "EXUNPR" },
    { kind: "mutual_fund", name: "Example Unpriced Fund" },
  ];
  for (const holding of unpriced) {
    await addEntry(page, {
      ...holding,
      account_institution: "Example Broking",
      event_type: "BUY",
      quantity: "10",
      price: "100",
      amount: "1000",
    });
  }
  for (const { name } of unpriced) {
    await page.goto(`${server.url}/holdings`);
    const panel = await openHolding(page, name);
    await panel.getByRole("button", { name: "Set price" }).click();
    await panel.getByLabel("Closing price (₹)").fill("150");
    await panel.getByRole("button", { name: "Save price" }).click();
    await expect(panel.getByTestId("manual-price-panel")).toContainText("Typed price:");
    await expect(panel).toContainText("₹1,500.00");
  }
});
