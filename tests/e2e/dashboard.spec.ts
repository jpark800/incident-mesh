import { expect, test } from "@playwright/test";

test("the dashboard shows the backend as healthy", async ({ page }) => {
  await page.goto("/");

  await expect(
    page.getByRole("heading", { name: "IncidentMesh" }),
  ).toBeVisible();
  const backend = page.getByRole("region", { name: "Backend" });
  await expect(backend.getByText("Healthy")).toBeVisible();
  await expect(backend.getByText("alertmanager")).toBeVisible();
  await expect(backend.getByText("legacy-monitor")).toBeVisible();
});
