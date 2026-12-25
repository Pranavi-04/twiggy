/// <reference lib="dom" />
import { expect, test, type Page } from "@playwright/test";

// Voice and suggestions with the API and the browser's speech engine faked: needs only a web
// server (npm run dev, then TWIGGY_URL=http://localhost:5173), no backend and no LLM key.

const PROFILE = {
  email: "a@example.com", name: "A", city: "Mumbai", locality: "", diet: "veg", allergens: [],
  custom_allergens: [], budget: null, budget_display: null,
};
const CART = {
  restaurant_id: null, restaurant_name: null, items: [], item_count: 0, subtotal: 0,
  delivery_fee: 0, total: 0, total_display: "₹0", eta_min: null, version: 0,
};
const PREVIEW = {
  stage: "confirm", in_cart: false, restaurant_name: "Chaat Hub", total: 120, total_display: "₹120",
  items: [{ dish_id: "D1", name: "Pav Bhaji", quantity: 1, unit_price: 120, line_total: 120, line_total_display: "₹120" }],
  eta_min: 25, high_value: false, over_budget: false, budget: null, expires_at: null,
};
const sse = (events: [string, unknown][]) =>
  events.map(([e, d]) => `event: ${e}\ndata: ${JSON.stringify(d)}\n\n`).join("");

/** Opens the app signed in; returns the messages the chat endpoint received. */
async function open(page: Page, { speech = true, suggestions = true } = {}): Promise<string[]> {
  const sent: string[] = [];
  await page.addInitScript((withSpeech) => {
    localStorage.setItem("twiggy.token", "twg_fake");
    const w = window as unknown as Record<string, unknown>;
    const spoken: string[] = [];
    w.spoken = spoken;
    Object.defineProperty(window, "speechSynthesis", {
      value: { speak: (u: { text: string }) => spoken.push(u.text), cancel: () => spoken.push("<cancel>") },
    });
    delete w.SpeechRecognition;
    delete w.webkitSpeechRecognition;
    if (!withSpeech) return;
    w.SpeechRecognition = class {
      onresult?: (e: unknown) => void;
      onerror?: (e: unknown) => void;
      onend?: () => void;
      start() {
        w.mic = {
          hear: (text: string) => this.onresult?.({ results: [Object.assign([{ transcript: text }], { isFinal: false })] }),
          fail: (error: string) => {
            this.onerror?.({ error });
            this.onend?.();
          },
          end: () => this.onend?.(),
        };
      }
      stop() {
        this.onend?.();
      }
      abort() {
        this.onend?.();
      }
    };
  }, speech);
  await page.route("**/api/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/api/me") return route.fulfill({ json: PROFILE });
    if (path === "/api/cart") return route.fulfill({ json: CART });
    if (path === "/api/suggestions")
      return suggestions
        ? route.fulfill({
            json: {
              headline: "Snack time! It's raining in Mumbai.",
              dishes: [{ dish_id: "D1", name: "Pav Bhaji", restaurant_name: "Chaat Hub", price_display: "₹120", message: "I'd like Pav Bhaji from Chaat Hub" }],
            },
          })
        : route.fulfill({ status: 500, json: { error: { code: "X", message: "down" } } });
    if (path === "/api/genie/chat") {
      sent.push(route.request().postDataJSON().message);
      return route.fulfill({
        contentType: "text/event-stream",
        body: sse([
          ["token", { text: "Here is your order:\n• 1 × Pav Bhaji: ₹1,120\nReply yes to place it." }],
          ["confirmation_required", PREVIEW],
          ["done", { thread_id: "t", outcome: "awaiting_confirmation", awaiting_reply: true }],
        ]),
      });
    }
    return route.fulfill({ json: [] });
  });
  await page.goto("/");
  await expect(page.getByTestId("chat-input")).toBeVisible();
  return sent;
}

const mic = (page: Page, method: "hear" | "fail" | "end", arg = "") =>
  page.evaluate(([m, a]) => (window as unknown as { mic: Record<string, (x: string) => void> }).mic[m](a), [method, arg]);

test("suggestions are shown and tapping one asks Genie", async ({ page }) => {
  const sent = await open(page);
  await expect(page.getByText("It's raining in Mumbai")).toBeVisible();
  await page.getByTestId("suggestions").getByRole("button", { name: /Pav Bhaji/ }).click();
  await expect(page.getByTestId("confirm-card")).toBeVisible();
  expect(sent).toEqual(["I'd like Pav Bhaji from Chaat Hub"]);
});

test("without suggestions the examples are shown", async ({ page }) => {
  await open(page, { suggestions: false });
  await expect(page.getByRole("button", { name: "Paneer biryani for two" })).toBeVisible();
});

test("a spoken request is sent, but a spoken yes only fills the box", async ({ page }) => {
  const sent = await open(page);
  await page.getByTestId("mic-button").click();
  await mic(page, "hear", "mujhe pav");
  await expect(page.getByTestId("chat-input")).toHaveValue("mujhe pav");
  await mic(page, "hear", "mujhe pav bhaji chahiye");
  await mic(page, "end");
  await expect(page.getByTestId("confirm-card")).toBeVisible();
  expect(sent).toEqual(["mujhe pav bhaji chahiye"]);

  await page.getByTestId("mic-button").click();
  await mic(page, "hear", "yes");
  await mic(page, "end");
  await expect(page.getByTestId("voice-note")).toHaveText("Check what I heard, then tap Send.");
  await expect(page.getByTestId("chat-input")).toHaveValue("yes");
  await page.waitForTimeout(300);
  expect(sent).toHaveLength(1);
  await page.getByTestId("send-button").click();
  await expect.poll(() => sent).toEqual(["mujhe pav bhaji chahiye", "yes"]);
});

test("a blocked microphone is explained", async ({ page }) => {
  const sent = await open(page);
  await page.getByTestId("mic-button").click();
  await mic(page, "fail", "not-allowed");
  await expect(page.getByTestId("voice-note")).toContainText("microphone is blocked");
  await expect(page.getByTestId("mic-button")).toHaveAttribute("aria-pressed", "false");
  expect(sent).toEqual([]);
});

test("no mic button where speech recognition is missing", async ({ page }) => {
  await open(page, { speech: false });
  await expect(page.getByTestId("mic-button")).toHaveCount(0);
});

test("read aloud is off by default, remembered, and stops for the mic", async ({ page }) => {
  await open(page);
  const spoken = () => page.evaluate(() => (window as unknown as { spoken: string[] }).spoken);
  const say = async (text: string) => {
    await page.getByTestId("chat-input").fill(text);
    await page.getByTestId("send-button").click();
    await expect(page.getByTestId("confirm-card")).toBeVisible();
  };
  await say("pav bhaji");
  expect((await spoken()).filter((s) => s !== "<cancel>")).toEqual([]);

  await page.getByTestId("read-aloud").click();
  await say("pav bhaji again");
  expect((await spoken()).filter((s) => s !== "<cancel>")).toEqual([
    "Here is your order:",
    "1 Pav Bhaji: 1120 rupees",
    "Reply yes to place it.",
  ]);
  await page.getByTestId("mic-button").click();
  expect((await spoken()).at(-1)).toBe("<cancel>");

  await page.reload();
  await expect(page.getByTestId("read-aloud")).toHaveAttribute("aria-pressed", "true");
});
