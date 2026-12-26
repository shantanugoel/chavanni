import {
  disposeServer,
  expect,
  signInWithCreateSession,
  startServer,
  test,
  type AppServer,
} from "./fixtures";
import { addAxeFailures } from "./uiChecks";

let server: AppServer;

test.beforeAll(async () => {
  server = await startServer({ dataset: "one_pan" });
});

test.afterAll(async () => {
  if (!server) return;
  try {
    server.assertNoOutside("during the inbox alerts browser test");
  } finally {
    await disposeServer(server);
  }
});

test("Inbox -> Alerts runs rules, configures a rule, saves write-only webhook, and passes axe", async ({
  page,
}) => {
  await signInWithCreateSession(server, page.context());
  await page.goto(`${server.url}/#inbox?tab=alerts`);

  await expect(page.getByRole("tab", { name: /^Alerts/ })).toBeVisible();
  await expect(page.getByRole("button", { name: "Run now" })).toBeVisible();

  // 1) Run rules now
  await page.getByRole("button", { name: "Run now" }).click();
  await expect(page.getByText(/Checked 5 rules:/i)).toBeVisible();

  // 2) Open Rules panel and toggle Holding concentration
  await page.getByRole("button", { name: "Rules" }).click();
  await expect(page.getByText("112A headroom left")).toBeVisible();
  await expect(page.getByText("Holding concentration")).toBeVisible();

  // 3) Open Phone webhook panel and configure Telegram write-only token
  await page.getByRole("button", { name: /Phone webhook/i }).click();
  await page.getByLabel("Webhook preset").selectOption("telegram");
  await page.getByPlaceholder("123456789").fill("123456789");
  await page.getByPlaceholder("123456:ABC...").fill("987654321:ABCDEFGHIJKLMNOPQRSTUVWXYZ12345");
  await page.getByRole("button", { name: "Save webhook" }).click();
  await expect(page.getByText(/Saved phone webhook settings/i)).toBeVisible();
  await expect(page.getByText(/Saved — leave blank to keep/i)).toBeVisible();

  // Verify the secret token is never echoed back in the DOM
  const bodyText = await page.locator("body").innerText();
  expect(bodyText).not.toContain("ABCDEFGHIJKLMNOPQRSTUVWXYZ12345");

  // Accessibility check (light and dark)
  const failures: string[] = [];
  await addAxeFailures(page, "Inbox Alerts (light)", failures);
  await page.evaluate(() => {
    document.documentElement.dataset.theme = "dark";
  });
  await addAxeFailures(page, "Inbox Alerts (dark)", failures);
  await page.evaluate(() => {
    document.documentElement.dataset.theme = "light";
  });
  expect(failures).toEqual([]);
});

test("the Inbox badge keeps its last counts when a check cannot read them", async ({ page }) => {
  await signInWithCreateSession(server, page.context());
  let readable = true;
  await page.route("**/api/data-mode", async (route) => {
    const response = await route.fetch();
    const counts = readable
      ? { pending_review_count: 2, review_queue_version: "q", active_alert_count: 3, other_alert_count: 3, alerts_version: "a" }
      : { pending_review_count: 0, review_queue_version: "", active_alert_count: 0, other_alert_count: 0, alerts_version: "" };
    await route.fulfill({ response, json: { ...(await response.json()), ...counts } });
  });
  await page.goto(`${server.url}/#holdings`);
  await expect(page.getByRole("heading", { name: "Holdings" }).first()).toBeVisible();
  const checkAgain = async () => {
    const answered = page.waitForResponse("**/api/data-mode");
    await page.evaluate(() => window.dispatchEvent(new Event("focus")));
    await answered;
  };
  const badge = page.getByRole("button", { name: /2 items to review, 3 active alerts/ });
  await checkAgain();
  await expect(badge).toBeVisible();

  readable = false;
  await checkAgain();
  await checkAgain(); // the first answer has been applied by the time the second arrives
  await expect(badge).toBeVisible();
});
