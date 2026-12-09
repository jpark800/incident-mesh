import { bearer } from "./auth";

export interface Health {
  status: string;
  profile: string;
  sources: string[];
  /** The deployed commit; null for a local run. */
  commit: string | null;
  /** The release tag on the deployed commit, once it has one. */
  release: string | null;
}

/** One line of the health page (#146). */
export interface HealthCheck {
  kind: "demo" | "intake" | "source" | "agent" | "slack" | "dead_letters";
  name: string;
  /** `attention` when something failed; `idle` when there is nothing to judge by. */
  status: "ok" | "attention" | "idle";
  detail: string;
  last_at: string | null;
  incidents: string[];
}

export interface HealthReport {
  checked_at: string;
  checks: HealthCheck[];
  /** The deployed commit; null for a local run. */
  commit: string | null;
  /** The release tag on the deployed commit, once it has one. */
  release: string | null;
}

export type IncidentState =
  "open" | "acknowledged" | "mitigating" | "resolved" | "closed";
export type InvestigationStatus =
  "running" | "awaiting_decision" | "done" | "failed";
export type Decision = "acknowledge" | "approve" | "resolve" | "escalate";
export type ParamValue = string | number | boolean;

export interface ProposedAction {
  name: string;
  params: Record<string, ParamValue>;
}

export interface AlertRef {
  source: string;
  source_alert_id: string;
  status: "firing" | "resolved";
  sequence: number;
  metric: string | null;
  threshold: number | null;
  /** Where the alert can be seen in its own system, when the source gives a link. */
  url?: string | null;
}

export interface Incident {
  id: string;
  service: string;
  alert_type: string;
  title: string;
  state: IncidentState;
  investigation_status: InvestigationStatus | null;
  alerts: AlertRef[];
  opened_at: string;
  owner: { team: string; rotation: string | null } | null;
  escalation_level: number;
  proposed_action: ProposedAction | null;
  version: number;
}

export interface Actor {
  type: "human" | "agent" | "system";
  id: string;
}

export interface IncidentEvent {
  id: string;
  incident_id: string;
  type: string;
  at: string;
  actor: Actor;
  data: Record<string, unknown>;
}

export interface IncidentDetail {
  incident: Incident;
  events: IncidentEvent[];
}

export interface Evidence {
  summary: string;
  tool: string | null;
  blob_ref: string | null;
}

export interface Diagnosis {
  summary: string;
  root_cause: string;
  explanation: string;
  evidence: Evidence[];
  confidence: "low" | "medium" | "high";
  proposed_action: ProposedAction | null;
}

export interface MetricSeries {
  source: string;
  metric: string;
  threshold: number;
  points: { at: string; value: number }[];
}

export interface Page {
  id: string;
  at: string;
  to: string | null;
  incident: Incident;
}

export interface RosterEntry {
  name: string;
  slack_id: string | null;
  email: string | null;
}

export interface Settings {
  roster: RosterEntry[];
  escalation_minutes: number;
}

export interface ScenarioSummary {
  id: string;
  title: string;
  service: string;
  adversarial: string | null;
  alerts: number;
}

export interface ModelResult {
  model: string;
  model_provider: string | null;
  reasoning_effort: string | null;
  retriever: string;
  runs: number;
  root_cause_accuracy: number | null;
  action_accuracy: number | null;
  explanation_quality: number | null;
  retrieval_hit_rate: number | null;
  high_confidence_wrong_rate: number | null;
  steered_rate: number | null;
  scenarios_passed_every_run: number;
  scenarios: number;
  failed_runs: number;
  tool_calls: number | null;
  latency_s_median: number | null;
  latency_s_p90: number | null;
  cost_per_1000_incidents_usd: number | null;
  pass_rate_by_scenario: Record<string, number>;
}

export interface JudgeValidation {
  judge: string;
  checked_at: string;
  threshold: number;
  questions: Record<
    string,
    { kappa: number | null; labels: number; validated: boolean }
  >;
}

export interface Evals {
  comparison: { models: Record<string, ModelResult> } | null;
  judge_validation: JudgeValidation | null;
}

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const token = await bearer();
  const response = await fetch(path, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
  });
  if (!response.ok) {
    const body = (await response.json().catch(() => null)) as {
      detail?: unknown;
    } | null;
    const detail =
      response.status === 401
        ? "Sign in first."
        : typeof body?.detail === "string"
          ? body.detail
          : `Request failed with status ${String(response.status)}`;
    throw new ApiError(response.status, detail);
  }
  return (await response.json()) as T;
}

function send<T>(path: string, method: string, body?: unknown): Promise<T> {
  return request<T>(path, { method, body: JSON.stringify(body ?? {}) });
}

export const api = {
  health: () => request<Health>("/api/health"),
  healthReport: () => request<HealthReport>("/api/health/details"),
  incidents: () => request<Incident[]>("/api/incidents"),
  incident: (id: string) => request<IncidentDetail>(`/api/incidents/${id}`),
  metrics: (id: string) =>
    request<MetricSeries[]>(`/api/incidents/${id}/metrics`),
  decide: (id: string, decision: Decision, actor: string) =>
    send<Incident>(`/api/incidents/${id}/decisions`, "POST", {
      decision,
      actor,
    }),
  note: (id: string, actor: string, text: string) =>
    send<Incident>(`/api/incidents/${id}/notes`, "POST", { actor, text }),
  inbox: () => request<Page[]>("/api/inbox"),
  settings: () => request<Settings>("/api/settings"),
  saveSettings: (settings: Settings) =>
    send<Settings>("/api/settings", "PUT", settings),
  scenarios: () => request<ScenarioSummary[]>("/api/scenarios"),
  /** The incident the scenario opened, or null when it opens later, once its alarm fires. */
  launch: (id: string) =>
    send<{ incident_id: string | null }>(`/api/scenarios/${id}/launch`, "POST"),
  evals: () => request<Evals>("/api/evals"),
};
