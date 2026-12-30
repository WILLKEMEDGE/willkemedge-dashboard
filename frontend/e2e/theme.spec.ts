import { expect, test, type Locator, type Page } from "@playwright/test";

import { mockApi, seedAuth } from "./helpers";

/** Light/dark mode, and the header's menus on a phone. */
test.use({ colorScheme: "light" });

test.beforeEach(async ({ page }) => {
  await mockApi(page);
});

const isDark = (page: Page) => page.evaluate(() => document.documentElement.classList.contains("dark"));

/** WCAG contrast of an element's text against its own background. */
const contrast = (el: Locator) =>
  el.evaluate((node) => {
    const rgb = (c: string) => c.match(/[\d.]+/g)!.slice(0, 3).map(Number);
    const lum = (c: number[]) => {
      const [r, g, b] = c.map((v) => (v / 255 <= 0.03928 ? v / 255 / 12.92 : ((v / 255 + 0.055) / 1.055) ** 2.4));
      return 0.2126 * r + 0.7152 * g + 0.0722 * b;
    };
    const style = getComputedStyle(node);
    const [a, b] = [lum(rgb(style.color)), lum(rgb(style.backgroundColor))];
    return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
  });

test("the header toggle switches the theme and remembers it", async ({ page }) => {
  await seedAuth(page);
  await page.goto("/settings");
  expect(await isDark(page)).toBe(false);

  await page.getByRole("button", { name: "Switch to dark mode" }).click();
  expect(await isDark(page)).toBe(true);
  await expect(page.locator('meta[name="theme-color"]').first()).toHaveAttribute("content", "#020617");

  await page.reload();
  expect(await isDark(page)).toBe(true);
  await page.getByRole("button", { name: "Switch to light mode" }).click();
  expect(await isDark(page)).toBe(false);
});

test("the sign-in page has the toggle, and follows the device until it is used", async ({ page }) => {
  await page.emulateMedia({ colorScheme: "dark" });
  await page.goto("/login");
  expect(await isDark(page)).toBe(true);
  await page.getByRole("button", { name: "Switch to light mode" }).click();
  await page.reload();
  expect(await isDark(page)).toBe(false);
});

test("the selected tab and menu item are readable in both themes", async ({ page }) => {
  await seedAuth(page);
  for (const name of ["Switch to dark mode", "Switch to light mode"]) {
    await page.goto("/reports");
    await page.getByRole("button", { name }).click();
    const tab = page.getByRole("tab", { selected: true });
    await expect.poll(() => contrast(tab)).toBeGreaterThan(4.5);
    const icon = page.locator('nav[aria-label="Primary"] span.bg-ink-900');
    if (await icon.isVisible()) await expect.poll(() => contrast(icon)).toBeGreaterThan(4.5);
  }
});

test("on a touch screen, fields never trigger iPhone zoom and links are big enough to tap", async ({ page }, info) => {
  test.skip(info.project.name !== "mobile", "touch rules only");
  await seedAuth(page);
  for (const path of ["/tenants", "/payments", "/reports", "/accounting", "/water", "/settings"]) {
    await page.goto(path);
    await expect(page.locator("main h1").first()).toBeVisible();
    const small = await page.evaluate(() =>
      [...document.querySelectorAll<HTMLElement>("input:not([type=checkbox], [type=radio]), select, textarea")]
        .filter((el) => parseFloat(getComputedStyle(el).fontSize) < 16)
        .map((el) => el.outerHTML.slice(0, 80)),
    );
    expect(small, path).toEqual([]);
  }
  await page.goto("/tenants/1");
  const back = page.getByRole("button", { name: "Back", exact: true });
  expect(Math.round((await back.boundingBox())!.height)).toBeGreaterThanOrEqual(36);
});

test("header menus stay on a small phone's screen", async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 740 });
  await seedAuth(page);
  await page.goto("/settings");

  const onScreen = async (el: Locator) => {
    const box = (await el.boundingBox())!;
    expect(box.x).toBeGreaterThanOrEqual(0);
    expect(box.x + box.width).toBeLessThanOrEqual(360);
  };

  await page.getByRole("button", { name: "Quick actions" }).click();
  await onScreen(page.getByRole("menu", { name: "Quick actions" }));
  await page.keyboard.press("Escape");

  await page.getByRole("button", { name: /^Notifications/ }).click();
  await onScreen(page.getByText("View dashboard →").locator("xpath=../.."));
  await page.getByRole("button", { name: "Close alerts" }).click();

  await page.getByRole("button", { name: "Search", exact: true }).click();
  const search = page.getByPlaceholder("Search tenants, units…");
  await search.fill("Mercy");
  await onScreen(page.locator("header").getByText("Mercy Murunga"));
  await page.getByRole("button", { name: "Close search" }).click();
  await expect(search).toBeHidden();
});
