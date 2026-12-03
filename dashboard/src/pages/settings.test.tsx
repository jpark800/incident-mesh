import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import { error, renderAt } from "@/test/render";

function person(position: number) {
  return within(
    screen.getByRole("listitem", { name: `Person ${String(position)}` }),
  );
}

test("edits the roster and timeout, then saves them", async () => {
  const calls = renderAt("/settings", {
    "PUT /api/settings": (body: unknown) => body,
  });
  await screen.findByRole("listitem", { name: "Person 2" });

  await userEvent.click(person(2).getByRole("button", { name: "Up" }));
  await userEvent.clear(person(1).getByRole("textbox", { name: "Email" }));
  await userEvent.type(
    person(2).getByRole("textbox", { name: "Email" }),
    "ana@example.com",
  );
  await userEvent.click(screen.getByRole("button", { name: "Add person" }));
  await userEvent.type(
    person(3).getByRole("textbox", { name: "Name" }),
    "Cleo",
  );
  await userEvent.type(
    person(3).getByRole("textbox", { name: "Slack ID" }),
    "U0CLEO",
  );
  await userEvent.click(person(1).getByRole("button", { name: "Down" }));
  await userEvent.click(person(2).getByRole("button", { name: "Remove" }));
  const timeout = screen.getByRole("spinbutton", {
    name: "Escalation timeout in minutes",
  });
  await userEvent.clear(timeout);
  await userEvent.type(timeout, "5");
  await userEvent.click(screen.getByRole("button", { name: "Save settings" }));

  expect(await screen.findByText("Saved")).toBeInTheDocument();
  expect(calls.find((call) => call.method === "PUT")?.body).toEqual({
    roster: [
      { name: "Ana", slack_id: "U0ANA", email: "ana@example.com" },
      { name: "Cleo", slack_id: "U0CLEO", email: null },
    ],
    escalation_minutes: 5,
  });
});

test("explains an empty roster", async () => {
  renderAt("/settings", {
    "/api/settings": { roster: [], escalation_minutes: 10 },
  });

  expect(
    await screen.findByText("Nobody is on the roster", { exact: false }),
  ).toBeInTheDocument();
});

test("shows why saving failed", async () => {
  renderAt("/settings", {
    "PUT /api/settings": () => error(422, "escalation_minutes must be above 0"),
  });

  await userEvent.click(
    await screen.findByRole("button", { name: "Save settings" }),
  );

  expect(await screen.findByRole("alert")).toHaveTextContent(
    "escalation_minutes must be above 0",
  );
});
