import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import { incident, pages } from "@/test/fixtures";
import { error, renderAt } from "@/test/render";

test("lists incidents with their state and sources", async () => {
  renderAt("/", { "/api/incidents": [incident] });

  const link = await screen.findByRole("link", { name: incident.title });
  expect(link).toHaveAttribute("href", "/incidents/inc-1");
  expect(screen.getByText("alertmanager, legacy-monitor")).toBeInTheDocument();
  expect(screen.getByText("Awaiting decision")).toBeInTheDocument();
});

test("points to the scenarios when there are no incidents", async () => {
  renderAt("/", { "/api/incidents": [] });

  expect(
    await screen.findByRole("link", { name: "Launch a scenario" }),
  ).toHaveAttribute("href", "/scenarios");
});

test("the inbox lists pages and acknowledges open incidents", async () => {
  const calls = renderAt("/inbox", {
    "/api/inbox": pages,
    "POST /api/incidents/inc-1/decisions": incident,
  });

  expect(await screen.findByText("Paged Ana")).toBeInTheDocument();
  expect(
    screen.getByText("Paged with nobody on the roster"),
  ).toBeInTheDocument();
  const [acknowledge] = screen.getAllByRole("button", { name: "Acknowledge" });
  await userEvent.click(acknowledge);

  expect(calls).toContainEqual({
    method: "POST",
    url: "/api/incidents/inc-1/decisions",
    body: { decision: "acknowledge", actor: "Ana" },
  });
});

test("the inbox shows why an acknowledgment failed", async () => {
  renderAt("/inbox", {
    "/api/inbox": pages,
    "POST /api/incidents/inc-1/decisions": () =>
      error(409, "Already acknowledged"),
  });

  await userEvent.click(
    await screen.findByRole("button", { name: "Acknowledge" }),
  );

  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Already acknowledged",
  );
});

test("the inbox says when nobody has been paged", async () => {
  renderAt("/inbox", { "/api/inbox": [] });

  expect(
    await screen.findByText("Nobody has been paged yet."),
  ).toBeInTheDocument();
});

test("replays list only closed incidents", async () => {
  renderAt("/replays", {
    "/api/incidents": [incident, { ...incident, id: "inc-0", state: "closed" }],
  });

  const links = await screen.findAllByRole("link", { name: incident.title });
  expect(links.map((link) => link.getAttribute("href"))).toEqual([
    "/replays/inc-0",
  ]);
});

test("replays say when nothing has closed", async () => {
  renderAt("/replays", { "/api/incidents": [incident] });

  expect(
    await screen.findByText("No incident has closed yet."),
  ).toBeInTheDocument();
});
