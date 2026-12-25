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
  server = await startServer({ dataset: "two_pan" });
});
test.afterAll(async () => {
  if (!server) return;
  try {
    server.assertNoOutside("during the update-notice tests");
  } finally {
    await disposeServer(server);
  }
});

const LINKS = {
  version: "9.8.7",
  release_url: "https://example.com/release",
  guide_url: "https://example.com/guide",
};
const INSTALLS = [
  { ...LINKS, kind: "mac", download_url: "https://example.com/Chavanni.dmg", commands: [] },
  { ...LINKS, kind: "docker", download_url: null, commands: ["docker compose pull", "docker compose up -d"] },
  {
    ...LINKS,
    kind: "source",
    download_url: null,
    commands: [
      "cd /srv/apps/chavanni",
      "git checkout v9.8.7",
      "pnpm --dir frontend install --frozen-lockfile && pnpm --dir frontend build",
    ],
  },
];

for (const update of INSTALLS) {
  test(`the update steps for ${update.kind} fit a phone and are accessible`, async ({ page, context }) => {
    await page.route("**/api/update", (route) =>
      route.fulfill({ json: { current_version: "0.5.0", checking: false, update } })
    );
    await page.setViewportSize({ width: 360, height: 740 });
    await signInWithCreateSession(server, context);
    await page.goto(`${server.url}/#overview`);
    await page.getByRole("button", { name: "How to update" }).click();
    await expect(page.getByRole("dialog")).toContainText("9.8.7");

    const failures: string[] = [];
    for (const theme of ["light", "dark"]) {
      await page.evaluate((mode) => {
        document.documentElement.dataset.theme = mode;
      }, theme);
      await addAxeFailures(page, `update steps (${theme})`, failures);
    }
    expect(failures).toEqual([]);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(360);

    await page.keyboard.press("Escape");
    await page.getByRole("button", { name: "Later" }).click();
    await expect(page.getByText(/9\.8\.7/)).toHaveCount(0);
  });
}
