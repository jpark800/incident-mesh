import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import type { HealthReport } from "@/api";
import { renderAt } from "@/test/render";

const report: HealthReport = {
  checked_at: "2026-12-05T10:00:00Z",
  checks: [
    {
      kind: "demo",
      name: "Demo environment",
      status: "ok",
      detail: "Scenarios can launch.",
      last_at: null,
      incidents: [],
    },
    {
      kind: "source",
      name: "alertmanager",
      status: "attention",
      detail: "Its latest status update failed (acknowledge: failed). 503",
      last_at: "2026-12-05T09:58:00Z",
      incidents: ["inc-1"],
    },
    {
      kind: "slack",
      name: "Slack",
      status: "idle",
      detail: "Not set up here.",
      last_at: null,
      incidents: [],
    },
  ],
};

test("shows each check's status and detail, linking its incidents", async () => {
  renderAt("/health", { "/api/health/details": report });

  const row = (await screen.findByText("alertmanager")).closest("li");
  expect(row).not.toBeNull();
  const source = within(row as HTMLElement);
  expect(source.getByText("Needs attention")).toBeInTheDocument();
  expect(
    source.getByText(
      "Its latest status update failed (acknowledge: failed). 503",
    ),
  ).toBeInTheDocument();
  expect(source.getByRole("link", { name: "inc-1" })).toHaveAttribute(
    "href",
    "/incidents/inc-1",
  );
  expect(screen.getByText("OK")).toBeInTheDocument();
  expect(screen.getByText("Nothing yet")).toBeInTheDocument();
});

test("the backend badge leads to the health page", async () => {
  renderAt("/", {
    "/api/incidents": [],
    "/api/health/details": report,
  });

  await userEvent.click(await screen.findByText("Backend healthy"));

  expect(
    await screen.findByRole("heading", { name: "Health" }),
  ).toBeInTheDocument();
});
