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
  commit: null,
  release: null,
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

test("says which build is running", async () => {
  renderAt("/health", {
    "/api/health/details": {
      ...report,
      commit: "0123456789abcdef0123456789abcdef01234567",
      release: "v0.1.0",
    },
  });

  expect(await screen.findByTitle(/^0123456789abcdef/)).toHaveTextContent(
    "0123456",
  );
  expect(screen.getByText("v0.1.0")).toBeInTheDocument();
});

test("marks a build with uncommitted changes", async () => {
  renderAt("/health", {
    "/api/health/details": {
      ...report,
      commit: "0123456789abcdef0123456789abcdef01234567-dirty",
    },
  });

  expect(await screen.findByTitle(/-dirty$/)).toHaveTextContent(
    /^0123456-dirty$/,
  );
});

test("says when it runs locally", async () => {
  renderAt("/health", { "/api/health/details": report });

  expect(await screen.findByText(/Running locally/)).toBeInTheDocument();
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
