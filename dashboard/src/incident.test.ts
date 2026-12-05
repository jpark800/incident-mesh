import { expect, test } from "vitest";
import type { Incident } from "./api";
import {
  decisions,
  describe,
  linkable,
  paged,
  sources,
  stateAfter,
} from "./incident";
import { events, incident } from "./test/fixtures";

test("every event reads as a plain sentence", () => {
  const steps = events.map(describe);

  expect(steps.map((step) => step.title)).toEqual([
    "Opened from alertmanager alert fp-1",
    "Paged Ana",
    "Investigation started",
    "Called alertmanager.query_logs",
    "Tool error from alertmanager.query_metrics",
    "Blocked a call to approve_action",
    "Blocked a call to close_incident",
    "Blocked a proposed set_concurrency",
    "Diagnosis: Errors began two minutes after v1.4.2 was deployed",
    "Grouped legacy-monitor alert chk-1 into this incident",
    "Repeat of alertmanager alert fp-1",
    "Note from Ana",
    "Escalated: nobody acknowledged in time",
    "Paged Ben",
    "Escalated by Ana",
    "Paged the inbox: nobody is on the roster",
    "Acknowledged by Ana",
    "Ana approved rollback_deploy",
    "Running rollback_deploy",
    "alertmanager: acknowledge not supported",
    "legacy-monitor: acknowledge applied",
    "rollback_deploy failed",
    "rollback_deploy succeeded",
    "Not recovered yet",
    "Recovery verified",
    "alertmanager reports alert fp-1 recovered",
    "Resolved by IncidentMesh",
    "Closed",
    "Resolution written to memory",
    "Investigation stopped",
    "Investigation failed",
    "Posted to Slack",
    "Something new",
  ]);
  expect(steps[3]).toMatchObject({
    detail: 'service="checkout", errors_only=true',
    output: "10 errors ...",
    tone: "agent",
  });
  expect(steps[4].output).toBe("Error: no metric");
  expect(steps[5]).toMatchObject({
    detail: 'action="rollback_deploy": not a read-only tool it was given',
    tone: "blocked",
  });
  expect(steps[6].detail).toBe("not a read-only tool");
  expect(steps[19].detail).toBe("clears when the metric recovers");
  expect(steps[20].detail).toBeNull();
});

test("each source lists the actions sent back to it", () => {
  const [first, second] = sources(incident, events);

  expect(first.results).toEqual([
    {
      action: "acknowledge",
      status: "not_supported",
      detail: "clears when the metric recovers",
    },
  ]);
  expect(second.results).toEqual([
    { action: "acknowledge", status: "applied", detail: null },
  ]);
});

test("only web addresses from a source are opened as links", () => {
  expect(linkable("https://legacy-monitor.example/checks/chk-1")).toBe(true);
  expect(linkable("javascript:alert(1)")).toBe(false);
  expect(linkable(null)).toBe(false);
  expect(linkable(undefined)).toBe(false);
});

test("the people paged are those at the latest escalation level", () => {
  expect(paged(events)).toEqual(["Nobody on the roster"]);
  expect(paged(events.slice(0, 14))).toEqual(["Ben"]);
  expect(paged([])).toEqual([]);
});

test("the decisions offered follow the incident's state", () => {
  const with_ = (changes: Partial<Incident>) =>
    decisions({ ...incident, ...changes });

  expect(with_({})).toEqual(["acknowledge", "approve", "resolve", "escalate"]);
  expect(with_({ state: "acknowledged" })).toEqual([
    "approve",
    "resolve",
    "escalate",
  ]);
  expect(with_({ investigation_status: "running" })).toEqual([
    "acknowledge",
    "resolve",
    "escalate",
  ]);
  expect(with_({ proposed_action: null })).toEqual([
    "acknowledge",
    "resolve",
    "escalate",
  ]);
  expect(with_({ state: "mitigating" })).toEqual(["resolve", "escalate"]);
  expect(with_({ state: "closed" })).toEqual([]);
});

test("a replay derives the state at each step", () => {
  const at = (type: string) =>
    stateAfter(events.slice(0, events.findIndex((e) => e.type === type) + 1));

  expect(stateAfter(events.slice(0, 1))).toBe("open");
  expect(at("acknowledged")).toBe("acknowledged");
  expect(at("action_started")).toBe("mitigating");
  expect(at("action_result")).toBe("acknowledged");
  expect(at("verified")).toBe("acknowledged");
  expect(at("resolved")).toBe("resolved");
  expect(stateAfter(events)).toBe("closed");
});
