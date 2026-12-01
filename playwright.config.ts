import { defineConfig, devices } from "@playwright/test";

const reuse = !process.env.CI;

export default defineConfig({
  testDir: "tests/e2e",
  forbidOnly: !reuse,
  use: { baseURL: "http://127.0.0.1:5173" },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: [
    {
      command: "uv run uvicorn --factory incimesh.app.main:app --port 8000",
      url: "http://127.0.0.1:8000/api/health",
      reuseExistingServer: reuse,
    },
    {
      command: "npm run dev -w dashboard",
      url: "http://127.0.0.1:5173",
      reuseExistingServer: reuse,
    },
  ],
});
