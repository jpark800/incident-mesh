import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useParams } from "react-router";
import { useActingAs } from "@/acting-as";
import {
  api,
  type Decision,
  type Diagnosis,
  type Incident,
  type IncidentEvent,
} from "@/api";
import { MetricChart } from "@/components/metric-chart";
import { InvestigationBadge, Loading, StateBadge } from "@/components/status";
import { Timeline } from "@/components/timeline";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { action, dateTime, label } from "@/format";
import {
  DECISIONS,
  decisions,
  diagnosis,
  linkable,
  paged,
  sources,
} from "@/incident";

export function IncidentPage() {
  const { id = "" } = useParams();
  const detail = useQuery({
    queryKey: ["incident", id],
    queryFn: () => api.incident(id),
    refetchInterval: (query) =>
      query.state.data?.incident.state === "closed" ? 5000 : 1500,
  });
  if (!detail.data) return <Loading error={detail.error} />;
  const { incident, events } = detail.data;
  const found = diagnosis(events);

  return (
    <div>
      <div className="mb-6">
        <p className="font-mono text-sm text-muted-foreground">
          {incident.id} on {incident.service}, opened{" "}
          {dateTime(incident.opened_at)}
        </p>
        <h1 className="mt-1 text-3xl font-semibold">{incident.title}</h1>
        <div className="mt-3 flex flex-wrap items-center gap-2 text-sm">
          <span className="text-muted-foreground">State</span>
          <StateBadge state={incident.state} />
          <span className="ml-3 text-muted-foreground">Investigation</span>
          <InvestigationBadge status={incident.investigation_status} />
        </div>
      </div>
      <div className="grid gap-6 lg:grid-cols-[1fr_22rem]">
        <div className="min-w-0 space-y-6">
          <DiagnosisCard diagnosis={found} incident={incident} />
          <MetricsCard incident={incident} />
          <Card>
            <CardHeader>
              <CardTitle>Timeline</CardTitle>
            </CardHeader>
            <CardContent>
              <Timeline events={events} />
            </CardContent>
          </Card>
        </div>
        <div className="space-y-6">
          <DecisionsCard incident={incident} />
          <SourcesCard incident={incident} events={events} />
          <Card>
            <CardHeader>
              <CardTitle>People</CardTitle>
            </CardHeader>
            <CardContent className="space-y-3 text-sm">
              <div>
                <p className="text-muted-foreground">Paged</p>
                <p>{paged(events).join(", ") || "Nobody yet"}</p>
              </div>
              <div>
                <p className="text-muted-foreground">Owning team</p>
                {incident.owner ? (
                  <p>
                    {incident.owner.team}
                    {incident.owner.rotation && (
                      <>
                        {", "}
                        <a
                          className="text-cerulean-text underline"
                          href={incident.owner.rotation}
                          target="_blank"
                          rel="noreferrer"
                        >
                          on-call rotation
                        </a>
                      </>
                    )}
                  </p>
                ) : (
                  <p>No owner listed</p>
                )}
              </div>
            </CardContent>
          </Card>
          <NotesCard incident={incident} events={events} />
        </div>
      </div>
    </div>
  );
}

function DiagnosisCard({
  diagnosis,
  incident,
}: {
  diagnosis: Diagnosis | null;
  incident: Incident;
}) {
  return (
    <Card>
      <CardHeader>
        <CardTitle>Diagnosis</CardTitle>
      </CardHeader>
      <CardContent>
        {diagnosis ? (
          <div className="space-y-3">
            <p className="text-lg font-medium">{diagnosis.summary}</p>
            <p className="text-sm">
              Root cause{" "}
              <span className="font-mono">{diagnosis.root_cause}</span>,{" "}
              {diagnosis.confidence} confidence
            </p>
            <p>{diagnosis.explanation}</p>
            {diagnosis.evidence.length > 0 && (
              <ul className="list-disc space-y-1 pl-5 text-sm">
                {diagnosis.evidence.map((evidence) => (
                  <li key={evidence.summary}>
                    {evidence.summary}
                    {evidence.tool && (
                      <span className="font-mono text-muted-foreground">
                        {" "}
                        ({evidence.tool})
                      </span>
                    )}
                  </li>
                ))}
              </ul>
            )}
            <p className="text-sm">
              Proposed action:{" "}
              <span className="font-mono">
                {incident.proposed_action
                  ? action(incident.proposed_action)
                  : "none"}
              </span>
            </p>
          </div>
        ) : (
          <p className="text-muted-foreground">
            {incident.investigation_status === "failed"
              ? "The investigation failed before a diagnosis."
              : "The agent is investigating."}
          </p>
        )}
      </CardContent>
    </Card>
  );
}

function MetricsCard({ incident }: { incident: Incident }) {
  const metrics = useQuery({
    queryKey: ["metrics", incident.id],
    queryFn: () => api.metrics(incident.id),
    refetchInterval: 5000,
  });
  if (!metrics.data || metrics.data.length === 0) return null;
  return (
    <Card>
      <CardHeader>
        <CardTitle>Metrics</CardTitle>
      </CardHeader>
      <CardContent className="space-y-6">
        {metrics.data.map((series) => (
          <MetricChart key={series.source + series.metric} series={series} />
        ))}
      </CardContent>
    </Card>
  );
}

function DecisionsCard({ incident }: { incident: Incident }) {
  const { name } = useActingAs();
  const client = useQueryClient();
  const decide = useMutation({
    mutationFn: (decision: Decision) => {
      if (name === null) throw new Error("Add yourself to the roster first.");
      return api.decide(incident.id, decision, name);
    },
    onSettled: () => client.invalidateQueries({ queryKey: ["incident"] }),
  });
  const shown = decisions(incident);
  return (
    <Card>
      <CardHeader>
        <CardTitle>Decide</CardTitle>
      </CardHeader>
      <CardContent className="space-y-3">
        {incident.proposed_action && shown.includes("approve") && (
          <p className="text-sm">
            Approving runs{" "}
            <span className="font-mono">
              {action(incident.proposed_action)}
            </span>
          </p>
        )}
        {shown.length > 0 ? (
          <div className="flex flex-wrap gap-2">
            {shown.map((decision) => (
              <Button
                key={decision}
                variant={decision === "approve" ? "default" : "secondary"}
                disabled={decide.isPending}
                onClick={() => {
                  decide.mutate(decision);
                }}
              >
                {DECISIONS[decision]}
              </Button>
            ))}
          </div>
        ) : (
          <p className="text-muted-foreground">
            {label(incident.state)}. Nothing is left to decide.
          </p>
        )}
        <p className="text-sm text-muted-foreground">
          Acting as {name ?? "nobody: add people in Settings"}
        </p>
        {decide.error && (
          <p role="alert" className="text-sm text-raspberry-text">
            {decide.error.message}
          </p>
        )}
      </CardContent>
    </Card>
  );
}

function SourcesCard({
  incident,
  events,
}: {
  incident: Incident;
  events: IncidentEvent[];
}) {
  return (
    <Card>
      <CardHeader>
        <CardTitle>Sources</CardTitle>
      </CardHeader>
      <CardContent>
        <ul aria-label="Sources" className="space-y-4 text-sm">
          {sources(incident, events).map(({ alert, results }) => (
            <li key={alert.source + alert.source_alert_id}>
              <p>
                <span className="font-mono">{alert.source}</span>{" "}
                {label(alert.status).toLowerCase()}
              </p>
              <p className="font-mono text-xs text-muted-foreground">
                {alert.source_alert_id}
              </p>
              {linkable(alert.url) && (
                <a
                  href={alert.url}
                  target="_blank"
                  rel="noreferrer"
                  className="text-xs underline underline-offset-2"
                >
                  Open in {alert.source}
                </a>
              )}
              <ul className="mt-1 space-y-1">
                {results.map((result, index) => (
                  <li key={index}>
                    {label(result.action)}: {label(result.status).toLowerCase()}
                    {result.detail && (
                      <span className="text-muted-foreground">
                        {" "}
                        ({result.detail})
                      </span>
                    )}
                  </li>
                ))}
              </ul>
            </li>
          ))}
        </ul>
      </CardContent>
    </Card>
  );
}

function NotesCard({
  incident,
  events,
}: {
  incident: Incident;
  events: IncidentEvent[];
}) {
  const { name } = useActingAs();
  const [text, setText] = useState("");
  const client = useQueryClient();
  const add = useMutation({
    mutationFn: (note: string) => {
      if (name === null) throw new Error("Add yourself to the roster first.");
      return api.note(incident.id, name, note);
    },
    onSuccess: () => {
      setText("");
      return client.invalidateQueries({ queryKey: ["incident"] });
    },
  });
  const notes = events.filter((event) => event.type === "note");
  return (
    <Card>
      <CardHeader>
        <CardTitle>Notes</CardTitle>
      </CardHeader>
      <CardContent className="space-y-3">
        {notes.length > 0 && (
          <ul className="space-y-2 text-sm">
            {notes.map((note) => (
              <li key={note.id}>
                <span className="font-medium">{note.actor.id}:</span>{" "}
                {String(note.data.text)}
              </li>
            ))}
          </ul>
        )}
        <form
          className="space-y-2"
          onSubmit={(event) => {
            event.preventDefault();
            add.mutate(text);
          }}
        >
          <Label htmlFor="note">Add a note</Label>
          <Textarea
            id="note"
            value={text}
            onChange={(event) => {
              setText(event.target.value);
            }}
            placeholder="Saved with the resolution when the incident closes"
          />
          <Button
            type="submit"
            variant="secondary"
            disabled={text.trim() === "" || add.isPending}
          >
            Add note
          </Button>
          {add.error && (
            <p role="alert" className="text-sm text-raspberry-text">
              {add.error.message}
            </p>
          )}
        </form>
      </CardContent>
    </Card>
  );
}
