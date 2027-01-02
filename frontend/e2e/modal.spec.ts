import { expect, test } from "@playwright/test";

import { hasNoHorizontalScroll, mockApi, seedAuth } from "./helpers";

/**
 * Dialogs must open inside the viewport.
 *
 * The page wrapper keeps a transform after its fade-in, which traps
 * `position: fixed` descendants. A modal rendered in place centred itself on
 * the whole page, so on a long page (tenant detail) it opened off-screen.
 * Runs on the desktop and the 375px mobile project.
 */
const OWNER = {
  id: 1, email: "owner@wilkem.test", username: "owner", first_name: "Wilson",
  last_name: "Osoro", role: "owner", capabilities: ["view_finance","record_money","forgive_money","view_property","manage_property","record_water","log_maintenance","send_messages","view_activity","manage_users", "manage_messaging", "report_problems"],
};

test.beforeEach(async ({ page }) => {
  await mockApi(page);
  await seedAuth(page);
  // Later routes win: an owner (who may void) and one payment to void.
  await page.route("**/api/auth/me/", (route) =>
    route.fulfill({ contentType: "application/json", body: JSON.stringify(OWNER) }),
  );
  await page.route("**/api/tenants/1/payment-history/", (route) =>
    route.fulfill({
      contentType: "application/json",
      body: JSON.stringify({
        total_paid: "3000.00", total_arrears: "0.00", security_deposit: "0.00",
        monthly_ledger: [], arrears: [],
        payments: [{
          id: 5, amount: "3000.00", payment_date: "2026-10-03", period_month: 10,
          period_year: 2026, source: "mpesa", reference: "UJ3ABC123",
          is_void: false, voided_at: null, void_reason: "",
        }, {
          id: 4, amount: "3000.00", payment_date: "2026-10-03", period_month: 10,
          period_year: 2026, source: "mpesa", reference: "UJ3OLD999",
          is_void: true, voided_at: "2026-10-12T09:00:00Z",
          void_reason: "Paid to the wrong unit — meant for RB405",
        }],
      }),
    }),
  );
  await page.addInitScript((user) => {
    localStorage.setItem("wk_user", JSON.stringify(user));
  }, OWNER);
});

// Payments are dated October 2026; the page opens on recent months only, so ask for all.
test("void dialog opens on screen from the tenant page", async ({ page }) => {
  await page.goto("/tenants/1?pay=all");
  await page.getByRole("button", { name: /Void payment of KES 3000/ }).click();

  const heading = page.getByText("Void payment", { exact: true });
  await expect(heading).toBeInViewport();
  await expect(page.getByLabel("Reason *")).toBeInViewport();
  // The action buttons sit in the footer — they must be reachable too.
  await expect(page.getByRole("button", { name: "Cancel" })).toBeInViewport();
  await expect(await hasNoHorizontalScroll(page)).toBe(true);
});

test("a voided payment stays on the tenant page, marked void", async ({ page }) => {
  await page.goto("/tenants/1?pay=all");
  await expect(page.getByText("Paid to the wrong unit — meant for RB405")).toBeVisible();
  // Only the live payment can be voided; the voided one has no button.
  await expect(page.getByRole("button", { name: /Void payment of KES 3000/ })).toHaveCount(1);
  await expect(await hasNoHorizontalScroll(page)).toBe(true);
});

test("payment history can be narrowed to one month", async ({ page }) => {
  await page.goto("/tenants/1?pay=all");
  await expect(page.getByText("2 payments")).toBeVisible();
  await page.getByLabel("Payment history period").selectOption("2026-10");
  await expect(page).toHaveURL(/pay=2026-10/);
  await expect(page.getByText("2 payments")).toBeVisible();
  // A month with no payments (reachable by link) says so instead of looking empty.
  await page.goto("/tenants/1?pay=2026-09");
  await expect(page.getByText("No payments in this period.", { exact: false })).toBeVisible();
});
