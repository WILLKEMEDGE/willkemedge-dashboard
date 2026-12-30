import { expect, test, type Page } from "@playwright/test";

import { hasNoHorizontalScroll, mockApi, seedAuth } from "./helpers";

/** The installed app: what it keeps on the phone, and how it behaves offline. */
test.use({ serviceWorkers: "allow" });

/** Load the dashboard, wait for the service worker, then reload so it is in charge. */
async function openInstalled(page: Page) {
  await page.goto("/dashboard");
  await page.evaluate(() => navigator.serviceWorker.ready);
  await page.reload();
  await expect(page.locator("main h1").first()).toBeVisible();
  expect(await page.evaluate(() => Boolean(navigator.serviceWorker.controller))).toBe(true);
}

test.beforeEach(async ({ page }) => {
  await mockApi(page);
  await seedAuth(page);
});

test("the manifest and its icons are served", async ({ page, request }) => {
  await page.goto("/login");
  const href = await page.locator('link[rel="manifest"]').getAttribute("href");
  const manifest = await (await request.get(href!)).json();
  expect(manifest).toMatchObject({ name: "Wilkem Ventures", display: "standalone", start_url: "/" });
  for (const icon of manifest.icons) {
    const res = await request.get(icon.src);
    expect(res.headers()["content-type"]).toContain("image/png");
  }
});

test("only the app's own files are cached, never API data", async ({ page }) => {
  await openInstalled(page);
  await page.goto("/tenants");
  await expect(page.getByText("Mercy Murunga").locator("visible=true").first()).toBeVisible();

  const cached = await page.evaluate(async () => {
    const urls: string[] = [];
    for (const name of await caches.keys()) {
      for (const req of await (await caches.open(name)).keys()) urls.push(req.url);
    }
    return urls;
  });
  expect(cached.length).toBeGreaterThan(5);
  const origin = new URL(page.url()).origin;
  expect(cached.filter((u) => !u.startsWith(origin) || u.includes("/api/"))).toEqual([]);
});

test("opening offline keeps the person signed in and says they are offline", async ({ page, context }) => {
  await openInstalled(page);
  // Mocked responses would still answer offline, so cut the API off as well.
  await page.unroute("**/api/**");
  await page.route("**/api/**", (r) => r.abort("internetdisconnected"));
  await context.setOffline(true);

  await page.goto("/settings");
  await expect(page.getByText(/you're offline/i)).toBeVisible();
  await expect(page.getByRole("heading", { name: "Settings", exact: true })).toBeVisible();
  expect(new URL(page.url()).pathname).toBe("/settings");
  expect(await page.evaluate(() => localStorage.getItem("wk_refresh"))).toBe("test-refresh");
  expect(await hasNoHorizontalScroll(page)).toBe(true);
});
