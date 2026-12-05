import type {
  AlertRef,
  Decision,
  Diagnosis,
  Incident,
  IncidentEvent,
  IncidentState,
} from "./api";
import { actor, label } from "./format";

export type Tone = "person" | "agent" | "blocked" | "system";

export interface Step {
  title: string;
  detail: string | null;
  tone: Tone;
  /** A tool's output, shown on request. */
  output?: string;
}

function text(event: IncidentEvent, key: string): string {
  const value = event.data[key];
  return typeof value === "string" ? value : JSON.stringify(value);
}

function args(event: IncidentEvent): string {
  return Object.entries(event.data.args as Record<string, unknown>)
    .map(([key, value]) => `${key}=${JSON.stringify(value)}`)
    .join(", ");
}

function alert(event: IncidentEvent): string {
  return `${text(event, "source")} alert ${text(event, "source_alert_id")}`;
}

/** What the timeline says about one event. */
export function describe(event: IncidentEvent): Step {
  const who = actor(event.actor);
  const person: Tone = event.actor.type === "human" ? "person" : "system";
  switch (event.type) {
    case "opened":
      return {
        title: `Opened from ${alert(event)}`,
        detail: text(event, "summary"),
        tone: "system",
      };
    case "alert_grouped":
      return {
        title: `Grouped ${alert(event)} into this incident`,
        detail: text(event, "summary"),
        tone: "system",
      };
    case "alert_echo":
      return {
        title: `Repeat of ${alert(event)}`,
        detail: null,
        tone: "system",
      };
    case "recovery_reported":
      return {
        title: `${text(event, "source")} reports alert ${text(event, "source_alert_id")} recovered`,
        detail: null,
        tone: "system",
      };
    case "page":
      return {
        title:
          event.data.to === null
            ? "Paged the inbox: nobody is on the roster"
            : `Paged ${text(event, "to")}`,
        detail: null,
        tone: "system",
      };
    case "acknowledged":
      return { title: `Acknowledged by ${who}`, detail: null, tone: person };
    case "escalated":
      return {
        title:
          event.actor.type === "human"
            ? `Escalated by ${who}`
            : "Escalated: nobody acknowledged in time",
        detail: null,
        tone: person,
      };
    case "investigation_started":
      return { title: "Investigation started", detail: null, tone: "agent" };
    case "tool_called":
      return {
        title: `${event.data.error === true ? "Tool error from" : "Called"} ${text(event, "tool")}`,
        detail: args(event),
        tone: "agent",
        output:
          text(event, "preview") +
          (Number(event.data.chars) > text(event, "preview").length
            ? " ..."
            : ""),
      };
    case "tool_call_rejected":
      return {
        title: `Blocked a call to ${text(event, "tool")}`,
        detail: [args(event), text(event, "reason")].filter(Boolean).join(": "),
        tone: "blocked",
      };
    case "proposal_rejected":
      return {
        title: `Blocked a proposed ${text(event, "action")}`,
        detail: text(event, "reason"),
        tone: "blocked",
      };
    case "diagnosis":
      return {
        title: `Diagnosis: ${text(event, "summary")}`,
        detail: null,
        tone: "agent",
      };
    case "approved":
      return {
        title: `${who} approved ${text(event, "action")}`,
        detail: null,
        tone: "person",
      };
    case "action_started":
      return {
        title: `Running ${text(event, "action")}`,
        detail: null,
        tone: "system",
      };
    case "action_result":
      return {
        title: `${text(event, "action")} ${event.data.succeeded === true ? "succeeded" : "failed"}`,
        detail: text(event, "detail"),
        tone: "system",
      };
    case "verified":
      return {
        title:
          event.data.recovered === true
            ? "Recovery verified"
            : "Not recovered yet",
        detail: null,
        tone: "system",
      };
    case "resolved":
      return { title: `Resolved by ${who}`, detail: null, tone: person };
    case "closed":
      return { title: "Closed", detail: null, tone: "system" };
    case "alert_action_result":
      return {
        title: `${text(event, "source")}: ${text(event, "action")} ${label(text(event, "status")).toLowerCase()}`,
        detail:
          typeof event.data.detail === "string" ? event.data.detail : null,
        tone: "system",
      };
    case "investigation_stopped":
      return {
        title: "Investigation stopped",
        detail: text(event, "reason"),
        tone: "agent",
      };
    case "investigation_resumed":
      return {
        title: "Investigation sent again",
        detail: `Nothing new for ${String(event.data.quiet_minutes)} minutes, so the sweeper restarted it from its last step.`,
        tone: "system",
      };
    case "investigation_failed":
      return {
        title: "Investigation failed",
        detail: text(event, "error"),
        tone: "agent",
      };
    case "written_back":
      return {
        title: "Resolution written to memory",
        detail: null,
        tone: "system",
      };
    case "note":
      return {
        title: `Note from ${who}`,
        detail: text(event, "text"),
        tone: "person",
      };
    case "slack_message":
      return { title: "Posted to Slack", detail: null, tone: "system" };
    default:
      return { title: label(event.type), detail: null, tone: "system" };
  }
}

export function diagnosis(events: IncidentEvent[]): Diagnosis | null {
  const found = events.filter((event) => event.type === "diagnosis").at(-1);
  return found ? (found.data as unknown as Diagnosis) : null;
}

export interface SourceStatus {
  alert: AlertRef;
  results: { action: string; status: string; detail: string | null }[];
}

/** Whether a source's link to its alert is safe to open: only web addresses are. */
export function linkable(url: string | null | undefined): url is string {
  return typeof url === "string" && /^https?:\/\//.test(url);
}

/** Each grouped alert, with every action sent back to its source and how it went. */
export function sources(
  incident: Incident,
  events: IncidentEvent[],
): SourceStatus[] {
  return incident.alerts.map((ref) => ({
    alert: ref,
    results: events
      .filter(
        (event) =>
          event.type === "alert_action_result" &&
          event.data.source === ref.source &&
          event.data.source_alert_id === ref.source_alert_id,
      )
      .map((event) => ({
        action: text(event, "action"),
        status: text(event, "status"),
        detail:
          typeof event.data.detail === "string" ? event.data.detail : null,
      })),
  }));
}

/** The people paged at the latest escalation level. */
export function paged(events: IncidentEvent[]): string[] {
  const pages = events.filter((event) => event.type === "page");
  const level = pages.at(-1)?.data.level;
  return [
    ...new Set(
      pages
        .filter((event) => event.data.level === level)
        .map((event) =>
          typeof event.data.to === "string"
            ? event.data.to
            : "Nobody on the roster",
        ),
    ),
  ];
}

const ACTIVE: IncidentState[] = ["open", "acknowledged", "mitigating"];

/** The decisions a person can take on the incident now. */
export function decisions(incident: Incident): Decision[] {
  const shown: Decision[] = [];
  if (incident.state === "open") shown.push("acknowledge");
  if (
    (incident.state === "open" || incident.state === "acknowledged") &&
    incident.investigation_status === "awaiting_decision" &&
    incident.proposed_action !== null
  ) {
    shown.push("approve");
  }
  if (ACTIVE.includes(incident.state)) shown.push("resolve", "escalate");
  return shown;
}

export const DECISIONS: Record<Decision, string> = {
  acknowledge: "Acknowledge",
  approve: "Approve proposed action",
  resolve: "Mark resolved",
  escalate: "Escalate",
};

/** The incident's state after each event, for replays. */
export function stateAfter(events: IncidentEvent[]): IncidentState {
  let state: IncidentState = "open";
  for (const event of events) {
    if (event.type === "acknowledged") state = "acknowledged";
    if (event.type === "action_started") state = "mitigating";
    if (event.type === "action_result" && event.data.succeeded !== true)
      state = "acknowledged";
    if (event.type === "verified" && event.data.recovered !== true)
      state = "acknowledged";
    if (event.type === "resolved") state = "resolved";
    if (event.type === "closed") state = "closed";
  }
  return state;
}
