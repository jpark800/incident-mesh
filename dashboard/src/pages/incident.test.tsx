import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import { diagnosis, events, incident, metrics } from "@/test/fixtures";
import { error, renderAt, type Responses } from "@/test/render";

function show(responses: Responses = {}) {
  return renderAt("/incidents/inc-1", {
    "/api/incidents/inc-1": { incident, events },
    "/api/incidents/inc-1/metrics": metrics,
    ...responses,
  });
}

test("shows the diagnosis, sources, people and timeline", async () => {
  show();

  expect(
    await screen.findByRole("heading", { name: incident.title }),
  ).toBeInTheDocument();
  expect(
    screen.getByText(diagnosis.summary, { selector: "p" }),
  ).toBeInTheDocument();
  expect(
    screen.getByText("(query_logs)", { exact: false }),
  ).toBeInTheDocument();
  const sources = screen.getByRole("list", { name: "Sources" });
  expect(within(sources).getByText("Acknowledge: applied")).toBeInTheDocument();
  expect(
    within(sources).getByRole("link", { name: "Open in legacy-monitor" }),
  ).toHaveAttribute("href", "https://legacy-monitor.example/checks/chk-1");
  expect(
    screen.getByRole("link", { name: "on-call rotation" }),
  ).toHaveAttribute("href", "https://oncall.example.com/payments");
  expect(screen.getByText("Nobody on the roster")).toBeInTheDocument();
  const timeline = screen.getByRole("list", { name: "Timeline" });
  expect(within(timeline).getAllByText("Blocked")).toHaveLength(3);
  expect(screen.getAllByText("Payment provider is fine")).toHaveLength(2);
  expect(
    await screen.findByText("alerting above", { exact: false }),
  ).toBeInTheDocument();
});

test("approves the proposed action as the person acting", async () => {
  const calls = show({
    "POST /api/incidents/inc-1/decisions": incident,
  });

  await userEvent.click(
    await screen.findByRole("button", { name: "Approve proposed action" }),
  );

  expect(calls).toContainEqual({
    method: "POST",
    url: "/api/incidents/inc-1/decisions",
    body: { decision: "approve", actor: "Ana" },
  });
});

test("shows why a decision was refused", async () => {
  show({
    "POST /api/incidents/inc-1/decisions": () =>
      error(403, "Ana proposed this action, so someone else must approve it"),
  });

  await userEvent.click(
    await screen.findByRole("button", { name: "Escalate" }),
  );

  expect(await screen.findByRole("alert")).toHaveTextContent(
    "someone else must approve it",
  );
});

test("adds a note as the person acting", async () => {
  const calls = show({ "POST /api/incidents/inc-1/notes": incident });
  const box = await screen.findByRole("textbox", { name: "Add a note" });

  await userEvent.type(box, "Rolled back by hand");
  await userEvent.click(screen.getByRole("button", { name: "Add note" }));

  expect(calls).toContainEqual({
    method: "POST",
    url: "/api/incidents/inc-1/notes",
    body: { actor: "Ana", text: "Rolled back by hand" },
  });
  expect(box).toHaveValue("");
});

test("asks for a roster before anyone can decide", async () => {
  show({ "/api/settings": { roster: [], escalation_minutes: 10 } });

  await userEvent.click(
    await screen.findByRole("button", { name: "Acknowledge" }),
  );
  await userEvent.type(screen.getByRole("textbox"), "x");
  await userEvent.click(screen.getByRole("button", { name: "Add note" }));

  expect(await screen.findAllByRole("alert")).toHaveLength(2);
  // Once where the actor is shown, and in each refusal.
  expect(screen.getAllByText("Add yourself to the roster first.")).toHaveLength(
    3,
  );
});

test("a closed incident has nothing left to decide", async () => {
  show({
    "/api/incidents/inc-1": {
      incident: { ...incident, state: "closed", owner: null },
      events: [],
    },
    "/api/incidents/inc-1/metrics": [],
  });

  expect(
    await screen.findByText("Closed. Nothing is left to decide."),
  ).toBeInTheDocument();
  expect(screen.getByText("No owner listed")).toBeInTheDocument();
  expect(screen.getByText("Nobody yet")).toBeInTheDocument();
  expect(screen.getByText("The agent is investigating.")).toBeInTheDocument();
  expect(
    screen.queryByRole("heading", { name: "Metrics" }),
  ).not.toBeInTheDocument();
});

test("says when the investigation failed before a diagnosis", async () => {
  show({
    "/api/incidents/inc-1": {
      incident: {
        ...incident,
        investigation_status: "failed",
        proposed_action: null,
        owner: { team: "payments", rotation: null },
      },
      events: [],
    },
  });

  expect(
    await screen.findByText("The investigation failed before a diagnosis."),
  ).toBeInTheDocument();
  expect(screen.getByText("payments")).toBeInTheDocument();
});

test("shows a proposal-free diagnosis", async () => {
  show({
    "/api/incidents/inc-1": {
      incident: {
        ...incident,
        proposed_action: null,
        investigation_status: "done",
      },
      events: [
        {
          ...events[8],
          data: { ...diagnosis, evidence: [], proposed_action: null },
        },
      ],
    },
  });

  expect(await screen.findByText("none")).toBeInTheDocument();
});

test("says when the incident cannot be loaded", async () => {
  renderAt("/incidents/inc-none");

  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Could not load: Not Found",
  );
});
