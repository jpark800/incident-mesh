import { defineConfig, devices } from "@playwright/test";

// Each test starts its own backend, serving the built dashboard (tests/e2e/backend.ts).
export default defineConfig({
  testDir: "tests/e2e",
  forbidOnly: !!process.env.CI,
  globalSetup: "./tests/e2e/global-setup.ts",
  timeout: 120_000,
  expect: { timeout: 15_000 },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
});
