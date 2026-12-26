/// <reference lib="dom" />
import { expect, test } from "@playwright/test";

// "My orders" in the web app. Needs a running Twiggy but no LLM key.
test("my orders lists past orders, newest first, and loads more", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("tab", { name: "Sign up" }).click();
  await page.getByLabel("Email", { exact: true }).fill(`orders-${Date.now()}@example.com`);
  await page.getByLabel("Password", { exact: true }).fill("correct-horse-battery");
  await page.getByLabel("Name", { exact: true }).fill("Asha");
  await page.getByLabel("City", { exact: true }).selectOption("Bengaluru");
  await page.getByLabel("Diet", { exact: true }).selectOption("veg");
  await page.getByRole("button", { name: "Create account" }).click();

  const open = page.getByTestId("my-orders");
  const drawer = page.getByRole("dialog", { name: "My orders" });
  await open.click();
  await expect(drawer).toContainText("No orders yet");
  await page.keyboard.press("Escape");
  await expect(drawer).toHaveCount(0);

  const ids = await page.evaluate(async () => {
    const call = async (method: string, path: string, body?: unknown) => {
      const r = await fetch(path, {
        method,
        headers: { Authorization: `Bearer ${localStorage.getItem("twiggy.token")}`, "Content-Type": "application/json" },
        body: body ? JSON.stringify(body) : undefined,
      });
      if (!r.ok) throw new Error(await r.text());
      return r.json();
    };
    const found = await call("GET", "/api/restaurants/search?q=dosa");
    const out: string[] = [];
    for (let i = 0; i < 21; i++) {
      await call("POST", "/api/cart/items", { dish_id: found.results[0].dishes[0].id });
      const p = await call("POST", "/api/orders/preview", {});
      out.push((await call("POST", "/api/orders", { confirmation_id: p.confirmation_id })).order_id);
    }
    return out;
  });

  await open.click();
  const cards = drawer.getByTestId("order-card");
  await expect(cards).toHaveCount(20);
  await expect(cards.first()).toContainText(ids[20]!);
  await expect(cards.first().getByTestId("line-qty")).toHaveText("1×");
  await page.screenshot({ path: "test-results/my-orders.png" });
  await drawer.getByRole("button", { name: "Load more" }).click();
  await expect(cards).toHaveCount(21);
  await expect(cards.last()).toContainText(ids[0]!);
  await expect(drawer.getByRole("button", { name: "Load more" })).toHaveCount(0);
});

test("clear cart empties it, and restore brings it back", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("tab", { name: "Sign up" }).click();
  await page.getByLabel("Email", { exact: true }).fill(`clear-${Date.now()}@example.com`);
  await page.getByLabel("Password", { exact: true }).fill("correct-horse-battery");
  await page.getByLabel("Name", { exact: true }).fill("Asha");
  await page.getByLabel("City", { exact: true }).selectOption("Bengaluru");
  await page.getByLabel("Diet", { exact: true }).selectOption("veg");
  await page.getByRole("button", { name: "Create account" }).click();
  const cart = page.getByTestId("cart-panel");
  await expect(cart).toContainText("Empty");
  await page.evaluate(async () => {
    const headers = { Authorization: `Bearer ${localStorage.getItem("twiggy.token")}`, "Content-Type": "application/json" };
    const found = await (await fetch("/api/restaurants/search?q=dosa", { headers })).json();
    const body = JSON.stringify({ dish_id: found.results[0].dishes[0].id });
    await fetch("/api/cart/items", { method: "POST", headers, body });
  });
  await page.reload();
  await expect(cart.getByTestId("line-qty")).toHaveText("1×");
  await page.screenshot({ path: "test-results/clear-cart.png" });
  await cart.getByTestId("clear-cart").click();
  await expect(cart).toContainText("Empty");
  await cart.getByTestId("recent-cart-button").click();
  await cart.getByTestId("recent-cart-restore").click();
  await expect(cart.getByTestId("line-qty")).toHaveText("1×");
});
