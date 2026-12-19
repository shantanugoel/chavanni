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
