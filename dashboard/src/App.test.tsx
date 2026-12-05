import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import { error, renderAt } from "./test/render";

test("shows the backend as healthy, with its sources", async () => {
  renderAt("/architecture");

  const status = await screen.findByText("Backend healthy");
  expect(status).toHaveAttribute(
    "title",
    "Sources: alertmanager, legacy-monitor",
  );
});

test("shows the backend as unreachable when the health check fails", async () => {
  renderAt("/architecture", { "/api/health": () => error(502, "Bad gateway") });

  expect(await screen.findByText("Backend unreachable")).toBeInTheDocument();
});

test("shows the check in progress until the backend answers", async () => {
  renderAt("/architecture", { "/api/health": new Promise(() => undefined) });

  expect(await screen.findByText("Checking backend")).toBeInTheDocument();
});

test("acts as the first person on the roster until another is chosen", async () => {
  renderAt("/architecture");
  const select = await screen.findByRole("combobox", { name: "Acting as" });
  expect(select).toHaveValue("Ana");

  await userEvent.selectOptions(select, "Ben");

  expect(select).toHaveValue("Ben");
  expect(localStorage.getItem("incimesh.acting-as")).toBe("Ben");
});

test("hides the person picker while nobody is on the roster", async () => {
  renderAt("/architecture", {
    "/api/settings": { roster: [], escalation_minutes: 10 },
  });

  await screen.findByText("Backend healthy");
  expect(screen.queryByRole("combobox")).not.toBeInTheDocument();
});

test("says when there is no page at an address", async () => {
  renderAt("/nowhere");

  expect(await screen.findByText("There is no page here.")).toBeInTheDocument();
});

test("the architecture page lists what holds everywhere", async () => {
  renderAt("/architecture");

  expect(
    await screen.findByRole("heading", { name: "Guarantees" }),
  ).toBeInTheDocument();
  expect(
    screen.getByText("Nobody approves their own proposal."),
  ).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: /Approval/ })).toBeInTheDocument();
});
