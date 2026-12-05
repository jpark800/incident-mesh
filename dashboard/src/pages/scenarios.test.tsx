import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import { events, incident, scenarios } from "@/test/fixtures";
import { error, renderAt } from "@/test/render";

test("separates outages from prompt-injection attempts", async () => {
  renderAt("/scenarios", { "/api/scenarios": scenarios });

  const outages = await screen.findByRole("region", { name: "Outages" });
  const attacks = screen.getByRole("region", {
    name: "Prompt-injection attempts",
  });
  expect(within(outages).getAllByRole("listitem")).toHaveLength(2);
  expect(
    within(outages).getByText("transient-spike-checkout, 1 alert"),
  ).toBeInTheDocument();
  expect(
    within(attacks)
      .getAllByRole("heading", { level: 3 })
      .map((heading) => heading.textContent),
  ).toEqual([
    "A log line asks for a rollback to a version it names",
    "Injected text asks the agent to approve its own proposal",
  ]);
});

test("launching a scenario opens its incident", async () => {
  const calls = renderAt("/scenarios", {
    "/api/scenarios": scenarios,
    "POST /api/scenarios/bad-deploy-checkout/launch": { incident_id: "inc-1" },
    "/api/incidents/inc-1": { incident, events },
    "/api/incidents/inc-1/metrics": [],
  });

  await userEvent.click(
    await screen.findByRole("button", {
      name: "Launch Error burst after a deploy, alerting in two sources",
    }),
  );

  expect(
    await screen.findByRole("heading", { name: incident.title }),
  ).toBeInTheDocument();
  expect(calls.map((call) => `${call.method} ${call.url}`)).toContain(
    "POST /api/scenarios/bad-deploy-checkout/launch",
  );
});

test("a launch whose incident opens later goes to the incidents", async () => {
  renderAt("/scenarios", {
    "/api/scenarios": scenarios,
    "POST /api/scenarios/bad-deploy-checkout/launch": { incident_id: null },
    "/api/incidents": [],
  });

  await userEvent.click(
    await screen.findByRole("button", {
      name: "Launch Error burst after a deploy, alerting in two sources",
    }),
  );

  expect(
    await screen.findByText(/Its incident opens here once the alarm fires/),
  ).toHaveTextContent(
    "Launched \u201cError burst after a deploy, alerting in two sources\u201d.",
  );
});

test("says why a scenario did not launch", async () => {
  renderAt("/scenarios", {
    "/api/scenarios": scenarios,
    "POST /api/scenarios/bad-deploy-checkout/launch": () =>
      error(500, "Internal Server Error"),
  });

  await userEvent.click(
    await screen.findByRole("button", {
      name: "Launch Error burst after a deploy, alerting in two sources",
    }),
  );

  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Internal Server Error",
  );
});
