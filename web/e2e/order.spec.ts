import { expect, test, type Page } from "@playwright/test";

async function signUp(page: Page) {
  await page.goto("/");
  await page.getByRole("tab", { name: "Sign up" }).click();
  await page.getByLabel("Email", { exact: true }).fill(`e2e-${Date.now()}@example.com`);
  await page.getByLabel("Password", { exact: true }).fill("correct-horse-battery");
  await page.getByLabel("Name", { exact: true }).fill("E2E Diner");
  await page.getByLabel("City", { exact: true }).selectOption("Bengaluru");
  await page.getByLabel("Diet", { exact: true }).selectOption("veg");
  await page.getByRole("button", { name: "peanut" }).click();
  await page.getByRole("button", { name: "Create account" }).click();
  await expect(page.getByText("no peanut", { exact: true })).toBeVisible();
}

async function say(page: Page, text: string) {
  await page.getByTestId("chat-input").fill(text);
  await page.getByTestId("send-button").click();
}

const card = (page: Page) => page.getByTestId("confirm-card");

test("a full order in the browser, including 'make it two'", async ({ page }) => {
  await signUp(page);

  await say(page, "I'd like a masala dosa please");
  await expect(card(page)).toBeVisible();
  await expect(card(page).getByTestId("line-qty").first()).toHaveText("1×");
  const single = await page.getByTestId("confirm-total").first().textContent();

  // Change -> "make it two": Genie sets the quantity and previews again.
  await card(page).getByTestId("change-button").click();
  await expect(page.getByTestId("chat-input")).toBeFocused();
  await say(page, "make it two");
  await expect(card(page)).toBeVisible();
  await expect(card(page).getByTestId("line-qty").first()).toHaveText("2×");
  // A suggestion is not in the user's cart until they press Confirm or Add to cart.
  await expect(page.getByTestId("cart-panel")).toContainText("Empty");
  expect(await page.getByTestId("confirm-total").first().textContent()).not.toBe(single);

  // The trace shows what Genie did, including constraints it added for the model.
  const trace = page.getByTestId("tool-trace").last();
  await trace.locator("summary").click();
  await expect(trace).toContainText("add_to_cart");
  await page.screenshot({ path: "../docs/genie-web.png" });

  await card(page).getByTestId("confirm-button").click();
  const order = page.getByTestId("order-card");
  await expect(order).toBeVisible();
  await expect(page.getByTestId("cart-panel")).toContainText("Empty");
  // The simulator moves it along (60x): Placed -> Accepted -> Preparing ...
  await expect(order.getByTestId("order-status")).not.toHaveText("Placed", { timeout: 60_000 });
});

test("Add to cart keeps the suggestion without ordering it", async ({ page }) => {
  await signUp(page);
  await say(page, "I'd like a masala dosa please");
  await expect(card(page)).toBeVisible();
  await card(page).getByTestId("add-to-cart-button").click();
  await expect(card(page)).toHaveCount(0);
  await expect(page.getByTestId("assistant-message").last()).toContainText("Added to your cart");
  await expect(page.getByTestId("cart-panel").getByTestId("line-qty").first()).toHaveText("1×");
  await expect(page.getByTestId("order-card")).toHaveCount(0);
});

test("a budget said in chat holds when asked for more", async ({ page }) => {
  await signUp(page);
  await say(page, "order something spicy under 300 that arrives in 30 minutes, I am vegetarian");
  await expect(card(page)).toBeVisible();

  await say(page, "make it two");
  // Two of anything here is above ₹300, so Genie must not offer a confirmation above the cap.
  const reply = page.getByTestId("assistant-message").last();
  await expect(reply).not.toContainText("Genie is thinking", { timeout: 120_000 });
  if (await card(page).isVisible()) {
    const total = Number((await page.getByTestId("confirm-total").first().textContent())!.replace(/[^\d]/g, ""));
    expect(total).toBeLessThanOrEqual(300);
  }
  await expect(page.getByTestId("order-card")).toHaveCount(0);
  console.log("Genie said:", await reply.innerText());
});
