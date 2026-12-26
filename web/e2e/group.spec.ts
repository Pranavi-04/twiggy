/// <reference lib="dom" />
import { expect, test, type Browser, type Page } from "@playwright/test";

// Two people, two browsers, one group order. Needs a running Twiggy but no LLM key.

async function signUp(page: Page, name: string, diet: string) {
  await page.getByRole("tab", { name: "Sign up" }).click();
  await page.getByLabel("Email", { exact: true }).fill(`${name}-${Date.now()}@example.com`);
  await page.getByLabel("Password", { exact: true }).fill("correct-horse-battery");
  await page.getByLabel("Name", { exact: true }).fill(name);
  await page.getByLabel("City", { exact: true }).selectOption("Bengaluru");
  await page.getByLabel("Diet", { exact: true }).selectOption(diet);
  await page.getByRole("button", { name: "Create account" }).click();
}

const api = (page: Page, method: string, path: string, body?: unknown) =>
  page.evaluate(
    async ([m, p, b]) => {
      const r = await fetch(p as string, {
        method: m as string,
        headers: { Authorization: `Bearer ${localStorage.getItem("twiggy.token")}`, "Content-Type": "application/json" },
        body: b === undefined ? undefined : JSON.stringify(b),
      });
      return r.json();
    },
    [method, path, body] as const,
  );

/** A signed-in veg host with a cart and a group order started from it. */
async function hostGroup(browser: Browser, cuisine: string): Promise<Page> {
  const host = await (await browser.newContext()).newPage();
  await host.goto("/");
  await signUp(host, "Asha", "veg");
  await expect(host.getByTestId("cart-panel")).toBeVisible();
  const found = await api(host, "GET", `/api/restaurants/search?q=${encodeURIComponent(cuisine)}`);
  // A restaurant that also serves non-veg food, which a veg host never sees on the menu.
  for (const hit of found.results) {
    const menu = await api(host, "GET", `/api/restaurants/${hit.restaurant.id}/menu?include_unsafe=true`);
    if (!menu.dishes.some((d: { veg_type: string }) => d.veg_type === "nonveg")) continue;
    await api(host, "POST", "/api/cart/items", { dish_id: hit.dishes[0].id });
    break;
  }
  await host.reload();
  await host.getByTestId("start-group").click();
  await expect(host.getByTestId("group-members")).toContainText("Asha");
  return host;
}

test("a friend joins from the link, adds a dish, and the host orders", async ({ browser }) => {
  const host = await hostGroup(browser, "dosa");
  await expect(host.getByLabel("Group order link")).toHaveValue(/#group=/);

  const friend = await (await browser.newContext()).newPage();
  await friend.goto(host.url());
  await expect(friend.getByText("join your friend's group order")).toBeVisible();
  await signUp(friend, "Ravi", "nonveg");
  await expect(friend.getByText("Asha is ordering from")).toBeVisible();
  await friend.getByTestId("join-button").click();
  // The friend's menu follows the friend's diet, not the veg host's.
  const add = friend.getByRole("button", { name: /^Add .*(Chicken|Mutton|Egg|Prawn|Fish|Crab|Rogan)/ }).first();
  await add.click();
  await expect(friend.getByTestId("group-members")).toContainText("1×");

  // The host sees it without reloading.
  await expect(host.getByTestId("group-members")).toContainText(/Ravi[\s\S]*(Chicken|Mutton|Egg|Prawn|Fish|Crab|Rogan)/, { timeout: 10_000 });
  await host.screenshot({ path: "test-results/group-host.png" });
  await host.getByTestId("review-button").click();
  await expect(host.getByTestId("confirm-card")).toBeVisible();
  await expect(friend.getByTestId("group-note")).toContainText("Asha is reviewing", { timeout: 10_000 });

  // Change reopens it for everyone; then the host reviews again and confirms.
  await host.getByTestId("change-button").click();
  await expect(friend.getByTestId("group-menu")).toBeVisible({ timeout: 10_000 });
  await host.getByTestId("review-button").click();
  await host.getByTestId("confirm-button").click();
  await expect(host.getByTestId("group-order-status")).toContainText("Ordered", { timeout: 10_000 });
  await expect(friend.getByTestId("group-order-status")).toContainText("Ordered", { timeout: 10_000 });

  // Back in the app, the dish the host ordered is no longer in the cart.
  await host.goto("/");
  await expect(host.getByTestId("cart-panel")).toContainText("Empty", { timeout: 10_000 });
});

test("above ₹2,000 the host must confirm twice", async ({ browser }) => {
  const host = await hostGroup(browser, "paneer");
  const add = host.getByTestId("group-menu").getByRole("button", { name: /^Add / }).first();
  const total = async () => Number((await host.getByTestId("group-total").innerText()).replace(/\D/g, ""));
  const items = host.getByTestId("group-menu").getByRole("button", { name: /^Add / });
  for (let i = 0; (await total()) <= 2000; i++) {
    const before = await total();
    const button = (await add.isEnabled()) ? add : items.nth(1);
    await button.click();
    await expect.poll(total).toBeGreaterThan(before);
    expect(i).toBeLessThan(25);
  }
  await host.getByTestId("review-button").click();
  await host.getByTestId("confirm-button").click();
  await expect(host.getByText("Second confirmation")).toBeVisible();
  await expect(host.getByTestId("group-order-status")).toHaveCount(0);
  await host.getByTestId("confirm-button").click();
  await expect(host.getByTestId("group-order-status")).toContainText("Ordered", { timeout: 10_000 });
});

test("a wrong link says so", async ({ browser }) => {
  const page = await (await browser.newContext()).newPage();
  await page.goto("/#group=nope");
  await signUp(page, "Lost", "veg");
  await expect(page.getByText("This group order does not exist")).toBeVisible();
});
