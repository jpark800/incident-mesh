import { act, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";
import { events, incident } from "@/test/fixtures";
import { renderAt } from "@/test/render";

afterEach(() => {
  vi.useRealTimers();
});

function replay() {
  renderAt("/replays/inc-1", {
    "/api/incidents/inc-1": {
      incident: { ...incident, state: "closed" },
      events,
    },
  });
}

function steps() {
  return within(screen.getByRole("list", { name: "Timeline" })).getAllByRole(
    "listitem",
  );
}

test("steps through the incident one event at a time", async () => {
  replay();

  expect(
    await screen.findByText(`Step 1 of ${String(events.length)}`),
  ).toBeInTheDocument();
  expect(steps()).toHaveLength(1);
  expect(screen.getByText("None yet")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Previous" })).toBeDisabled();

  for (let i = 0; i < 8; i++) {
    await userEvent.click(screen.getByRole("button", { name: "Next" }));
  }
  expect(steps()).toHaveLength(9);
  expect(
    screen.getByText("rollback_deploy(service=checkout, to_version=v1.4.1)"),
  ).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Previous" }));
  expect(steps()).toHaveLength(8);
});

test("plays to the end, then starts over", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const three = events.slice(0, 3);
  renderAt("/replays/inc-1", {
    "/api/incidents/inc-1": { incident, events: three },
  });
  const user = userEvent.setup({
    advanceTimers: (ms) => vi.advanceTimersByTime(ms),
  });

  await user.click(await screen.findByRole("button", { name: "Play" }));
  expect(screen.getByRole("button", { name: "Pause" })).toBeInTheDocument();
  for (let i = 0; i < three.length; i++) {
    await act(() => vi.advanceTimersByTimeAsync(700));
  }

  expect(screen.getByText("Step 3 of 3")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();
  await user.click(screen.getByRole("button", { name: "Play" }));
  expect(screen.getByText("Step 1 of 3")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Pause" }));
  expect(screen.getByRole("button", { name: "Play" })).toBeInTheDocument();
});

test("a replay without a proposed action says so", async () => {
  renderAt("/replays/inc-1", {
    "/api/incidents/inc-1": {
      incident,
      events: [
        { ...events[8], data: { ...events[8].data, proposed_action: null } },
      ],
    },
  });

  expect(await screen.findByText("No action proposed")).toBeInTheDocument();
});
