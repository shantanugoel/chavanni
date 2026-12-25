import fs from "node:fs";
import path from "node:path";
import type { Page } from "@playwright/test";
import { disposeServer, expect, signInWithCreateSession, startServer, test, type AppServer } from "./fixtures";
import { addAxeFailures, addOverflowFailures } from "./uiChecks";

let server: AppServer;
test.beforeAll(async () => {
  server = await startServer({ dataset: "two_pan" });
});
test.afterAll(async () => {
  if (server) await disposeServer(server);
});

/** Opens the app with a theme already saved, as on a later visit. */
async function openWith(page: Page, theme: string, mode: string, place: string) {
  await page.addInitScript(
    ([look, light]) => {
      if (localStorage.getItem("chavanni_look")) return;
      localStorage.setItem("chavanni_look", look);
      localStorage.setItem("chavanni_theme", light);
    },
    [theme, mode]
  );
  await signInWithCreateSession(server, page.context());
  // "load" would wait for the theme's files too, which one test holds back.
  await page.goto(`${server.url}${place}`, { waitUntil: "domcontentloaded" });
}

const privacyButton = (page: Page) => page.getByRole("button", { name: /^(Privacy|Masked)/ }).first();

test("letters typed on a dropdown choose from it and never reach the page shortcuts", async ({ page }) => {
  await openWith(page, "passbook", "light", "/#holdings");
  await expect(page.getByRole("tab", { name: /^Positions/ })).toBeVisible();
  const masked = await privacyButton(page).getAttribute("aria-pressed");
  const url = page.url();
  await page.getByRole("combobox").first().focus();
  await page.keyboard.type("pgt", { delay: 60 });
  await expect(privacyButton(page)).toHaveAttribute("aria-pressed", masked!);
  // "/" jumps to the table's search box, but not from here.
  await page.keyboard.press("Escape");
  await page.getByRole("combobox").first().focus();
  await page.keyboard.press("/");
  await expect(page.getByRole("combobox").first()).toBeFocused();
  expect(page.url()).toBe(url);

  // Away from a field the shortcuts still work.
  await page.evaluate(() => (document.activeElement as HTMLElement).blur());
  await page.keyboard.type("gt", { delay: 60 });
  await expect(page).toHaveURL(/tax/);
});

test("a saved theme that arrives late leaves a half-filled form alone", async ({ page }) => {
  let release: () => void = () => {};
  const held = new Promise<void>((done) => (release = done));
  await page.route("**/assets/kit-*", async (route) => {
    await held;
    await route.continue();
  });
  await openWith(page, "quartz", "light", "/#holdings");
  await page.getByRole("button", { name: "Add transaction" }).first().click();
  const panel = page.getByRole("complementary").filter({ has: page.locator("form") });
  // The panel puts the focus on its first control once it is open.
  await expect(panel.getByRole("combobox").first()).toBeFocused();
  const field = panel.getByRole("textbox").first();
  await field.fill("Made Up");
  const arrived = page.waitForResponse(/assets\/kit-.*\.js/);
  release();
  await (await arrived).finished();
  await page.waitForTimeout(500);
  await expect(field).toBeFocused();
  await page.keyboard.type(" gt");
  await expect(field).toHaveValue("Made Up gt");
  await expect(page.locator("html")).not.toHaveClass(/quartz/);

  // The next visit has the files and opens in the theme.
  await page.reload();
  await expect(page.locator("html")).toHaveClass(/quartz/);
});

for (const theme of ["passbook", "graphite", "contrast", "quartz", "glaze", "lime", "sodium"]) {
  test(`${theme} shows the hand cursor over everything that can be pressed`, async ({ page }) => {
    await openWith(page, theme, "light", "/#holdings");
    await expect(page.locator("html")).toHaveAttribute("data-look", theme);
    for (const place of ["/#holdings", "/#settings?tab=general", "/#settings?tab=system"]) {
      await page.goto(`${server.url}${place}`);
      const readyRole =
        place === "/#holdings" ? "tab" : place === "/#settings?tab=general" ? "radio" : "switch";
      await expect(page.locator("main").getByRole(readyRole).first()).toBeVisible();
      // A dropdown's trigger keeps the arrow, as a desktop menu does.
      const wrong = await page
        .locator('button:not([role="combobox"]), [role="switch"], [role="checkbox"]')
        .evaluateAll((controls) =>
          controls
            .filter((el) => el.getClientRects().length > 0)
            .filter((el) => {
              const off = el.matches(':disabled, [aria-disabled="true"], [data-disabled]');
              return getComputedStyle(el).cursor !== (off ? "not-allowed" : "pointer");
            })
            .map((el) => `${el.getAttribute("aria-label") ?? el.textContent}: ${getComputedStyle(el).cursor}`)
        );
      expect(wrong, place).toEqual([]);
    }
  });
}

for (const [theme, name] of [["quartz", "Quartz"], ["glaze", "Glaze"], ["lime", "Lime"], ["sodium", "Sodium"]]) {
  test(`${name} loads from this server, is kept, and stays readable in light and dark`, async ({ page }) => {
    const problems: string[] = [];
    page.on("console", (m) => m.type() === "error" && problems.push(m.text()));
    page.on("pageerror", (e) => problems.push(String(e)));
    page.on("request", (r) => {
      if (!r.url().startsWith(server.url) && !r.url().startsWith("data:")) problems.push(`outside request: ${r.url()}`);
    });
    await openWith(page, "passbook", "light", "/#settings?tab=system");
    await page.getByRole("button", { name: /^Theme:/ }).click();
    await page.getByRole("dialog").getByRole("radio", { name: new RegExp(`^${name}`) }).click();
    await expect(page.locator("html")).toHaveClass(new RegExp(theme));
    await page.keyboard.press("Escape");
    await page.reload();
    await expect(page.locator("html")).toHaveClass(new RegExp(theme));

    const failures: string[] = [];
    for (const mode of ["light", "dark"]) {
      await page.evaluate((m) => localStorage.setItem("chavanni_theme", m), mode);
      for (const place of ["/#settings?tab=general", "/#settings?tab=family", "/#settings?tab=system", "/#holdings"]) {
        await page.goto(`${server.url}${place}`);
        await page.reload();
        await expect(page.locator("html")).toHaveAttribute("data-theme", mode);
        await expect(page.locator("main").getByRole("heading").first()).toBeVisible();
        await addAxeFailures(page, `${name} ${place} (${mode})`, failures);
      }
    }
    await page.setViewportSize({ width: 390, height: 844 });
    await addOverflowFailures(page, `${name} holdings at 390px`, failures);
    expect(failures, failures.join("\n")).toEqual([]);
    expect(problems).toEqual([]);
  });

  test(`${name} shows a whole warning, and Enter never confirms it`, async ({ page }) => {
    await openWith(page, theme, "light", "/#settings?tab=system");
    const folder = path.join(server.temp.root, "second-backups");
    fs.mkdirSync(folder, { recursive: true });
    const headers = { Origin: server.url };
    for (const saved of [
      await page.request.patch(`${server.url}/api/settings/preferences`, {
        headers,
        data: { preferences: { backup_second_dir: folder }, confirm_backup_second_dir: true },
      }),
      await page.request.put(`${server.url}/api/settings/second-backup/encryption`, {
        headers,
        data: { passphrase: "correct horse battery staple" },
      }),
    ]) {
      expect(saved.ok(), await saved.text()).toBe(true);
    }
    let turnedOff = false;
    page.on("request", (r) => (turnedOff ||= r.method() === "DELETE"));
    for (const [width, height] of [[1280, 800], [390, 844], [640, 320]]) {
      await page.setViewportSize({ width, height });
      await page.reload();
      await page.getByRole("button", { name: "Turn off encryption" }).click();
      const dialog = page.getByRole("alertdialog", { name: "Turn off encryption?" });
      await expect(dialog.getByRole("button", { name: "Cancel" })).toBeFocused();
      const cut = await dialog
        .getByRole("heading")
        .evaluate((el) => el.clientWidth === 0 || el.scrollWidth > el.clientWidth);
      expect(cut, `title cut off at ${width}px`).toBe(false);
      for (const words of [/Anyone who can open this folder/, /you still need their passphrase/]) {
        await dialog.getByText(words).scrollIntoViewIfNeeded();
        await expect(dialog.getByText(words)).toBeInViewport({ ratio: 0.9 });
      }
      await dialog.getByRole("button", { name: "Cancel" }).focus();
      await page.keyboard.press("Enter");
      await expect(dialog).toHaveCount(0);
    }
    expect(turnedOff).toBe(false);
  });
}

for (const theme of ["passbook", "quartz", "glaze", "lime", "sodium"]) {
  test(`${theme}: what blocks an import is readable beside the commit button`, async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 1000 });
    await openWith(page, theme, "light", "/inbox");
    // A theme that arrives after the file is chosen waits for the next visit, and Passbook would be tested instead.
    if (theme !== "passbook") await expect(page.locator("html")).toHaveClass(new RegExp(theme));
    await page.locator('input[type="file"]').setInputFiles({
      name: "tradebook-RM4730.csv",
      mimeType: "text/csv",
      buffer: Buffer.from(
        "symbol,isin,trade_date,exchange,segment,series,trade_type,auction,quantity,price,trade_id,order_id,order_execution_time\n" +
          "RELIANCE,INE002A01018,2025-09-10,NSE,EQ,EQ,buy,false,3,1000.00,T1,1,2025-09-10T10:00:00\n"
      ),
    });
    await page.getByRole("button", { name: /^Preview/ }).first().click();
    const failures: string[] = [];
    const blockers = page.getByRole("alert").filter({ hasText: "ZERODHA-RM4730" });
    for (const width of [1440, 1024, 390]) {
      await page.setViewportSize({ width, height: 1000 });
      await expect(blockers).toBeVisible();
      const box = (await blockers.boundingBox())!;
      expect(box.width, `${width}px wide window`).toBeGreaterThan(250);
      expect(box.height, `${width}px wide window`).toBeLessThan(160);
      // Inside the page's 16px gutter, so it doesn't stick out of its card on a phone.
      expect(box.x + box.width, `${width}px wide window`).toBeLessThan(width - 16);
      await addOverflowFailures(page, `${theme} import preview at ${width}px`, failures);
    }
    expect(failures).toEqual([]);
  });
}

test("Settings General picks a theme, keeps focus on the chosen radio, and survives reload", async ({
  page,
}) => {
  await openWith(page, "passbook", "light", "/#settings");
  await expect(page.getByRole("tab", { name: "General" })).toHaveAttribute("aria-selected", "true");
  const quartz = page.locator("main").getByRole("radio", { name: /^Quartz/ });
  await quartz.click();
  await expect(page.locator("html")).toHaveClass(/quartz/);
  await expect(quartz).toBeFocused();

  // Kit themes keep the space-y-4 gap between the Settings tab bar and the content below it.
  const tabGap = await page.getByRole("tablist", { name: "Settings sections" }).evaluate((list) => {
    const tabsRoot = list.parentElement!;
    const content = tabsRoot.nextElementSibling as HTMLElement;
    return content.getBoundingClientRect().top - tabsRoot.getBoundingClientRect().bottom;
  });
  expect(tabGap).toBeGreaterThanOrEqual(12);

  // Opening the top-bar Theme menu on General and switching themes keeps focus in the menu.
  await page.getByRole("button", { name: /^Theme:/ }).click();
  const dialog = page.getByRole("dialog");
  const graphite = dialog.getByRole("radio", { name: /^Graphite/ });
  await graphite.click();
  await expect(page.locator("html")).toHaveAttribute("data-look", "graphite");
  await expect(graphite).toBeFocused();
  await page.keyboard.press("Escape");

  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("data-look", "graphite");
  await expect(page.locator("main").getByRole("radio", { name: /^Graphite/ })).toBeChecked();

  // Pressing g s from another Settings tab resets to General.
  await page.goto(`${server.url}/#settings?tab=mcp`);
  await expect(page.getByRole("tab", { name: "Connected apps & AI" })).toHaveAttribute("aria-selected", "true");
  await page.keyboard.type("gs", { delay: 60 });
  await expect(page.getByRole("tab", { name: "General" })).toHaveAttribute("aria-selected", "true");

  // On a phone width, opening the last Settings tab scrolls it into view in both our tabs and Lime.
  await page.setViewportSize({ width: 390, height: 844 });
  for (const look of ["graphite", "lime"]) {
    await page.evaluate((id) => localStorage.setItem("chavanni_look", id), look);
    await page.goto(`${server.url}/#settings?tab=mcp`);
    await page.reload();
    await expect(page.locator("html")).toHaveAttribute("data-look", look);
    await expect(page.getByRole("tab", { name: "Connected apps & AI" })).toBeInViewport({ ratio: 0.9 });
  }
});
