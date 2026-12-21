import { defineConfig, devices } from "@playwright/test";

// Runs against a live Twiggy (default: the Docker stack). Genie calls the real LLM, so this is
// not part of CI: `npm run e2e` needs GEMINI_API_KEY configured on the server.
export default defineConfig({
  testDir: "./e2e",
  timeout: 240_000,
  expect: { timeout: 120_000 },
  workers: 1,
  reporter: [["list"]],
  use: {
    ...devices["Desktop Chrome"],
    baseURL: process.env.TWIGGY_URL ?? "http://localhost:8010",
    viewport: { width: 1360, height: 860 },
    trace: "retain-on-failure",
    actionTimeout: 15_000,
  },
});
