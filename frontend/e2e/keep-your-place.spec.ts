import type { Browser, Page } from "@playwright/test";
import { expect, signInWithCreateSession, test, type AppServer } from "./fixtures";
import { HOLDING } from "./testData";

async function open(server: AppServer, page: Page, hash: string) {
  await signInWithCreateSession(server, page.context());
  await page.goto(`${server.url}/${hash}`);
}

const menu = (page: Page, name: string) =>
  page.getByRole("navigation", { name: "Primary" }).getByRole("button", { name });

const positions = (page: Page) => page.getByRole("tab", { name: /Positions \(/ });

/** Signs out every other browser, as Settings → Security does. */
async function signOutOthers(server: AppServer, browser: Browser) {
  const context = await browser.newContext();
  await signInWithCreateSession(server, context, { fresh: true });
  const res = await context.request.post(`${server.url}/api/settings/sessions/sign-out-others`, {
    headers: { Origin: server.url },
  });
  expect(res.ok(), await res.text()).toBe(true);
  await context.close();
}

test("signing in again after the session ended keeps a typed transaction and an open edit", async ({
  appServer,
  browser,
  page,
}) => {
  test.setTimeout(120_000);
  await open(appServer, page, "#overview");
  await menu(page, "Holdings").click();
  await expect(positions(page)).toBeVisible();
  await page.locator("tr", { hasText: HOLDING.name }).first().click();
  // This form starts filled in from the holding, so anything that resets it would show.
  await page.getByRole("button", { name: "Record transaction for this holding" }).click();
  const panel = page.getByRole("complementary", { name: "Add manual transaction or asset" });
  await panel.getByLabel("Price / NAV").fill("123.45");

  await signOutOthers(appServer, browser);
  await panel.getByRole("button", { name: "Save transaction" }).click();
  const signedOut = page.getByText("You were signed out.", { exact: true });
  await expect(signedOut).toBeVisible();
  await expect(positions(page)).toBeHidden(); // no figures behind the sign-in screen
  await page.keyboard.press("Escape"); // would close the panel if it reached the page
  await page.goBack();
  await expect(signedOut).toBeVisible();

  const link = appServer.runCli(["auth", "create-session"]).split(/\s+/).pop() ?? "";
  await page.evaluate((hash) => (window.location.hash = hash), new URL(link).hash);
  await expect(signedOut).toHaveCount(0);
  await expect(panel.getByLabel("Price / NAV")).toHaveValue("123.45");
  expect(page.url()).toContain("#holdings");
  await panel.getByRole("button", { name: "Save transaction" }).click();
  await expect(panel).toHaveCount(0);

  // The same with an edit in the list, and signing in from another tab.
  await page.getByRole("tab", { name: /Ledger events/ }).click();
  await page.getByPlaceholder("Filter rows…").fill(HOLDING.name);
  await page.getByRole("button", { name: /^Edit event/ }).first().click();
  const fees = page.getByLabel(/^Fees/).first();
  await fees.fill("7.77");
  await signOutOthers(appServer, browser);
  await page.evaluate(() => window.dispatchEvent(new Event("focus")));
  await expect(signedOut).toBeVisible();
  await signInWithCreateSession(appServer, page.context(), { fresh: true });
  await page.evaluate(() => window.dispatchEvent(new Event("focus")));
  await expect(signedOut).toHaveCount(0);
  await expect(fees).toHaveValue("7.77");
});

test("an open dialog doesn't cover the sign-in screen, and is still there afterwards", async ({
  appServer,
  browser,
  page,
}) => {
  test.setTimeout(120_000);
  await open(appServer, page, "#settings?tab=system");
  const signedOut = page.getByText("You were signed out.", { exact: true });
  const dialog = page.getByRole("alertdialog", { name: "Delete all saved statements?" });
  // Each of these themes has its own kind of dialog.
  for (const look of ["passbook", "quartz", "glaze", "lime", "sodium"]) {
    await page.evaluate((id) => localStorage.setItem("chavanni_look", id), look);
    await page.reload();
    await page.getByRole("button", { name: "Delete saved statements" }).click();
    await expect(dialog).toBeVisible();
    await signOutOthers(appServer, browser);
    await page.evaluate(() => window.dispatchEvent(new Event("focus")));
    await expect(signedOut).toBeVisible();
    await expect(dialog).toBeHidden();
    await page.getByRole("button", { name: /^Theme/ }).click();
    await expect(page.getByRole("radio", { name: "High contrast" })).toBeInViewport();
    await signInWithCreateSession(appServer, page.context(), { fresh: true });
    await page.evaluate(() => window.dispatchEvent(new Event("focus")));
    await expect(signedOut).toHaveCount(0);
    await dialog.getByRole("button", { name: "Cancel" }).click();
    await expect(dialog).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Delete saved statements" })).toBeEnabled();
  }
});

test("Back returns to the page before, asks about typed text and never gets stuck", async ({
  appServer,
  page,
}) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await open(appServer, page, "");
  await expect(menu(page, "Summary")).toHaveAttribute("aria-current", "page");
  await expect(page).toHaveURL(/#overview$/);
  const start = await page.evaluate(() => window.history.length);
  await menu(page, "Holdings").click();
  await expect(positions(page)).toBeVisible();
  await page.locator("tr", { hasText: HOLDING.name }).first().click();
  await expect(page.getByRole("complementary", { name: HOLDING.name })).toBeVisible();
  await menu(page, "Tax").click();
  await expect(page).toHaveURL(/#tax$/);
  expect(await page.evaluate(() => window.history.length)).toBe(start + 2);

  await page.goBack();
  await expect(positions(page)).toBeVisible();
  await page.getByRole("button", { name: "Add transaction / asset" }).click();
  const panel = page.getByRole("complementary", { name: "Add manual transaction or asset" });
  await panel.getByLabel("Instrument name").fill("Half typed Ltd");
  await page.goBack();
  const question = panel.getByRole("alertdialog", { name: "Close without saving?" });
  await question.getByRole("button", { name: "Keep editing" }).click();
  await expect(panel.getByLabel("Instrument name")).toHaveValue("Half typed Ltd");
  await expect(page).toHaveURL(/#holdings/);
  await page.goBack();
  await question.getByRole("button", { name: "Discard" }).click();
  await expect(menu(page, "Summary")).toHaveAttribute("aria-current", "page");
  await expect(panel).toHaveCount(0);
  await expect(page).toHaveURL(/#overview$/);

  // An old Inbox link that now opens Settings must not catch Back.
  await page.evaluate(() => (window.location.hash = "#inbox?tab=jobs"));
  await expect(menu(page, "Settings")).toHaveAttribute("aria-current", "page");
  await page.goBack();
  await expect(menu(page, "Summary")).toHaveAttribute("aria-current", "page");
});

test("in sample data, ✕ closes a holding after scrolling, and the page stays where it was", async ({
  appServer,
  page,
}) => {
  test.setTimeout(120_000);
  await open(appServer, page, "#holdings");
  await expect(positions(page)).toBeVisible();
  await page.evaluate(() => fetch("/api/sample-data/enter", { method: "POST" }));
  await page.reload();
  const bar = page.getByRole("status", { name: "Sample data" });
  for (const width of [1440, 1920]) {
    await page.setViewportSize({ width, height: 900 });
    await expect(bar).toBeVisible();
    const row = page.locator("tr", { hasText: "Asian Paints Ltd" }).first();
    await row.scrollIntoViewIfNeeded();
    const before = await page.evaluate(() => window.scrollY);
    expect(before).toBeGreaterThan(300);
    await row.click();
    // The "Loading…" panel has the same name and its own ✕, so wait for the holding itself.
    const panel = page.getByRole("complementary", { name: "Asian Paints Ltd" });
    await expect(panel.getByRole("heading", { name: /^Transactions \(/ })).toBeVisible();
    // A real click where the button is drawn, not one Playwright would redirect.
    const box = await page.getByRole("button", { name: "Close panel" }).boundingBox();
    if (!box) throw new Error("no close button");
    await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
    await expect(panel).toHaveCount(0);
    await expect(bar).toBeVisible();
    await expect(row).toBeInViewport();
  }
});

test("a contribution can be repeated every month, and the holding opens again with all of them", async ({
  appServer,
  page,
}) => {
  await open(appServer, page, "#holdings");
  await page.evaluate(() => fetch("/api/sample-data/enter", { method: "POST" }));
  await page.reload();
  const epf = "Employees' Provident Fund (Aarav)";
  await page.locator("tr", { hasText: epf }).first().click();
  const holding = page.getByRole("complementary", { name: epf });
  const heading = holding.getByRole("heading", { name: /^Transactions \(/ });
  const count = async () => Number((await heading.innerText()).match(/\d+/)?.[0]);
  const before = await count();
  await holding.getByRole("button", { name: /^Duplicate transaction/ }).first().click();

  const form = page.getByRole("complementary", { name: "Duplicate transaction" });
  const first = form.getByLabel("Trade date");
  await expect(first).toBeFocused();
  await expect(form.getByLabel("Contribution amount (₹)")).not.toHaveValue("");
  const [year, month, day] = (await first.inputValue()).split("-");
  await form.getByLabel(/Repeat every month until/).fill([year, month, day].join("-"));
  await first.fill([Number(year) - 1, month, day].join("-"));
  const save = form.getByRole("button", { name: /^Save \d+ transactions$/ });
  const adding = Number((await save.innerText()).match(/\d+/)?.[0]);
  expect(adding).toBeGreaterThan(10);
  await save.click();
  await expect.poll(count).toBe(before + adding);
});

test("a page not opened before still opens while the server is down, and recovers", async ({
  appServer,
  page,
}) => {
  await open(appServer, page, "#holdings");
  await expect(positions(page)).toBeVisible();
  await page.waitForResponse((res) => /assets\/TaxPage.*\.js/.test(res.url()));
  await page.waitForLoadState("networkidle");
  await page.route("**/*", (route) => route.abort("connectionrefused"));
  await menu(page, "Reconcile").click();
  await expect(page.getByRole("heading", { name: "Chavanni can't be reached" })).toBeVisible();
  await page.unroute("**/*");
  await page.getByRole("button", { name: "Try again" }).click();
  await expect(page.getByRole("heading", { name: "Chavanni can't be reached" })).toHaveCount(0);
  await expect(page.getByRole("heading", { name: "Reconcile", level: 1 })).toBeAttached();
});
