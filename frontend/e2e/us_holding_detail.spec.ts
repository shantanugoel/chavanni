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
  await page.getByRole("button", { name: "Explore with sample data" }).click();
  await expect(page.getByRole("status", { name: "Sample data" })).toBeVisible();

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
