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

test.beforeAll(async () => {
  server = await startServer({ dataset: "empty" });
});

test.afterAll(async () => {
  if (!server) return;
  try {
    server.assertNoOutside("during US holding detail browser checks");
  } finally {
    await disposeServer(server);
  }
});

test("sample US holding shows dollar figures, gain split, and manual price in dark mode and phone width", async ({
  page,
}) => {
  await page.addInitScript(() => {
    localStorage.setItem("chavanni_look", "passbook");
    localStorage.setItem("chavanni_theme", "dark");
  });
  await signInWithCreateSession(server, page.context());

  // Desktop dark mode: enter Sample Data mode and open Apple Inc in Holdings.
  await page.setViewportSize({ width: 1280, height: 850 });
  await page.goto(server.url);
  const sampleStatus = page.getByRole("status", { name: "Sample data" });
  const enterSample = page.getByRole("button", { name: "Explore with sample data" });
  await expect(sampleStatus.or(enterSample)).toBeVisible();
  if (await enterSample.isVisible()) {
    await enterSample.click();
  }
  await expect(sampleStatus).toBeVisible();

  await page.getByRole("navigation", { name: "Primary" }).getByRole("button", { name: "Holdings" }).click();
  await expect(page.getByRole("tab", { name: /^Positions/ })).toBeVisible();

  await page.locator("table").getByText("Apple Inc").first().click();
  const foreignSummary = page.getByTestId("foreign-price-summary");
  await expect(foreignSummary).toBeVisible();
  await expect(page.getByTestId("foreign-gain-split")).toBeVisible();
  await expect(foreignSummary).toContainText("$");
  await expect(foreignSummary).toContainText("FX rate:");
  await expect(page.getByTestId("foreign-gain-split")).toContainText("Share price:");
  await expect(page.getByTestId("foreign-gain-split")).toContainText("Rupee (FX):");

  const desktopIssues: string[] = [];
  await addOverflowFailures(page, "US holding detail desktop dark", desktopIssues);
  await addAxeFailures(page, "US holding detail desktop dark", desktopIssues);
  expect(desktopIssues).toEqual([]);

  // Privacy mode masks dollar and rupee amounts.
  const privacyBtn = page.getByRole("button", { name: /^(Privacy|Masked)/ }).first();
  await privacyBtn.click();
  await expect(foreignSummary).toContainText("$ •••••");
  await privacyBtn.click();

  // Phone width (390px) in dark mode: zero horizontal overflow and all foreign figures visible.
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(foreignSummary).toBeVisible();
  await expect(page.getByTestId("foreign-gain-split")).toBeVisible();
  const phoneIssues: string[] = [];
  await addOverflowFailures(page, "US holding detail phone dark", phoneIssues);
  expect(phoneIssues).toEqual([]);
});

test("sample RSU holding and manual USD RSU vest + cover sale flow work in dark mode and phone width", async ({
  page,
}) => {
  await page.addInitScript(() => {
    localStorage.setItem("chavanni_look", "passbook");
    localStorage.setItem("chavanni_theme", "dark");
  });
  await signInWithCreateSession(server, page.context());

  await page.setViewportSize({ width: 1280, height: 850 });
  await page.goto(server.url);
  const sampleStatus = page.getByRole("status", { name: "Sample data" });
  const enterSample = page.getByRole("button", { name: "Explore with sample data" });
  await expect(sampleStatus.or(enterSample)).toBeVisible();
  if (await enterSample.isVisible()) {
    await enterSample.click();
  }
  await expect(sampleStatus).toBeVisible();

  await page.getByRole("navigation", { name: "Primary" }).getByRole("button", { name: "Holdings" }).click();
  await expect(page.getByRole("tab", { name: /^Positions/ })).toBeVisible();

  // Sample Microsoft Corp RSU holding: 10 older buy + 40 vest - 14 cover sale = 36 shares.
  await page.locator("table").getByText("Microsoft Corp").first().click();
  await expect(page.getByTestId("foreign-price-summary")).toBeVisible();
  await expect(page.getByText("Cover sale").first()).toBeVisible();

  const desktopIssues: string[] = [];
  await addOverflowFailures(page, "RSU holding detail desktop dark", desktopIssues);
  await addAxeFailures(page, "RSU holding detail desktop dark", desktopIssues);
  expect(desktopIssues).toEqual([]);

  // Add a USD RSU vest with sell-to-cover tax from the Add transaction drawer.
  await page.getByRole("button", { name: "Close panel" }).click();
  await page.getByRole("button", { name: "Add transaction / asset" }).click();
  const addDrawer = page.getByRole("complementary", { name: "Add manual transaction or asset" });
  await expect(addDrawer).toBeVisible();
  await addDrawer.getByLabel("Event type").selectOption("RSU_VEST");
  await addDrawer.getByLabel("Currency").selectOption("USD");
  await addDrawer.getByLabel("Instrument name").fill("Acme RSU Corp");
  await addDrawer.getByLabel("Ticker").fill("ACMR");
  await addDrawer.getByLabel("Allotment / vest date").fill("2025-05-15");
  await addDrawer.getByLabel("Shares vested").fill("20");
  await addDrawer.getByLabel("Market value per share ($)").fill("100.00");
  await addDrawer.getByLabel("Tax at vest").selectOption("sell_to_cover");
  await addDrawer.getByLabel("Shares sold to cover").fill("7");
  await addDrawer.getByLabel("Cover sale price ($)").fill("102.00");
  await addDrawer.getByLabel("Cover sale date").fill("2025-05-16");

  // Verify the drawer has no overflow at 390px phone width before saving.
  await page.setViewportSize({ width: 390, height: 844 });
  const drawerPhoneIssues: string[] = [];
  await addOverflowFailures(page, "RSU add drawer phone dark", drawerPhoneIssues);
  expect(drawerPhoneIssues).toEqual([]);

  await page.setViewportSize({ width: 1280, height: 850 });
  await addDrawer.getByRole("button", { name: "Save transaction" }).click();
  await expect(addDrawer).toBeHidden();

  // Open the newly added holding and verify vest + cover sale appear, then delete the vest.
  await page.locator("table").getByText("Acme RSU Corp").first().click();
  const detailDrawer = page.getByRole("complementary", { name: "Acme RSU Corp" });
  await expect(detailDrawer.getByText("Cover sale").first()).toBeVisible();
  await expect(detailDrawer.getByText("RSU vest").first()).toBeVisible();

  const vestRow = detailDrawer.locator("tr", { hasText: "RSU vest" }).first();
  await vestRow.getByRole("button", { name: /^Delete transaction/ }).click();
  await expect(detailDrawer.getByText(/linked cover sale/i)).toBeVisible();
  await detailDrawer.getByRole("button", { name: "Delete", exact: true }).click();
  await expect(detailDrawer.getByText("Cover sale")).toHaveCount(0);
});
