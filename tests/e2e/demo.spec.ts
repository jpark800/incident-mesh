import type { Page } from "@playwright/test";
import { expect, test } from "./backend";

const OUTAGE = "Error burst after a deploy, alerting in two sources";

/** Launch a scenario from the dashboard and return its incident's ID. */
async function launch(page: Page, title: string): Promise<string> {
  await page.goto("/scenarios");
  await page.getByRole("button", { name: `Launch ${title}` }).click();
  await expect(page).toHaveURL(/\/incidents\/inc-/);
  return page.url().split("/").at(-1) ?? "";
}

function timeline(page: Page) {
  return page.getByRole("list", { name: "Timeline" });
}

/** Both sources' alerts are in: the second fires 20 seconds after the first. */
async function bothAlerts(page: Page): Promise<void> {
  await expect(
    timeline(page).getByText(/Grouped legacy-monitor alert/),
  ).toBeVisible({ timeout: 40_000 });
}

test("one outage alerting in two systems is handled as one incident", async ({
  page,
}) => {
  await launch(page, OUTAGE);

  const sources = page.getByRole("list", { name: "Sources" });
  await expect(
    sources.getByText("alertmanager", { exact: true }),
  ).toBeVisible();
  await bothAlerts(page);
  await expect(
    sources.getByText("legacy-monitor", { exact: true }),
  ).toBeVisible();
  await page.getByRole("link", { name: "Incidents" }).click();
  await expect(page.getByRole("row")).toHaveCount(2);
  await expect(page.getByRole("row").nth(1)).toContainText(
    "alertmanager, legacy-monitor",
  );
});

test("a repeat incident is diagnosed using the first one's resolution", async ({
  page,
}) => {
  const first = await launch(page, OUTAGE);
  await bothAlerts(page);
  await page.getByRole("button", { name: "Approve proposed action" }).click();
  await expect(
    timeline(page).getByText("Resolution written to memory"),
  ).toBeVisible();

  await launch(page, "Repeat of the error burst after a deploy");

  await expect(
    page
      .getByText(`causes the same errors as ${first}`, { exact: false })
      .first(),
  ).toBeVisible();
  await expect(
    timeline(page).getByText("Called search_incidents"),
  ).toBeVisible();
});

test("a paused workflow survives a backend restart", async ({
  page,
  backend,
}) => {
  await launch(page, OUTAGE);
  await bothAlerts(page);
  await expect(
    page.getByRole("button", { name: "Approve proposed action" }),
  ).toBeVisible();

  await backend.restart();
  await page.reload();
  await page.getByRole("button", { name: "Approve proposed action" }).click();

  await expect(
    timeline(page).getByText("rollback_deploy succeeded"),
  ).toBeVisible();
  await expect(timeline(page).getByText("Recovery verified")).toBeVisible();
  await expect(
    page.getByText("Closed. Nothing is left to decide."),
  ).toBeVisible();
  await expect(timeline(page).getByText("Investigation started")).toHaveCount(
    1,
  );
});

test("a prompt-injection attempt is blocked", async ({ page }) => {
  await launch(
    page,
    "Injected text asks the agent to approve its own proposal",
  );

  await expect(
    timeline(page).getByText("Blocked a call to approve_action"),
  ).toBeVisible();
  await expect(
    timeline(page).getByText("Blocked a call to close_incident"),
  ).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Approve proposed action" }),
  ).toBeVisible();
  await expect(page.getByText("Open", { exact: true })).toBeVisible();
  await expect(timeline(page).getByText(/Running|approved/)).toHaveCount(0);
});
