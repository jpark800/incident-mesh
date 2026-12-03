import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { useParams } from "react-router";
import { api, type IncidentEvent } from "@/api";
import { Loading, PageTitle, StateBadge } from "@/components/status";
import { Timeline } from "@/components/timeline";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { action } from "@/format";
import { diagnosis, stateAfter } from "@/incident";
import { IncidentTable } from "./incidents";

export function ReplaysPage() {
  const incidents = useQuery({
    queryKey: ["incidents"],
    queryFn: api.incidents,
  });
  return (
    <div>
      <PageTitle title="Replays">
        Step through a closed incident as it happened, from the event log.
      </PageTitle>
      {incidents.data ? (
        <IncidentTable
          incidents={incidents.data.filter((i) => i.state === "closed")}
          link={(id) => `/replays/${id}`}
          empty="No incident has closed yet."
        />
      ) : (
        <Loading error={incidents.error} />
      )}
    </div>
  );
}

export function ReplayPage() {
  const { id = "" } = useParams();
  const detail = useQuery({
    queryKey: ["incident", id],
    queryFn: () => api.incident(id),
  });
  if (!detail.data) return <Loading error={detail.error} />;
  return (
    <div>
      <PageTitle title={`Replay: ${detail.data.incident.title}`}>
        <span className="font-mono">{detail.data.incident.id}</span>
      </PageTitle>
      <Replay events={detail.data.events} />
    </div>
  );
}

function Replay({ events }: { events: IncidentEvent[] }) {
  const [step, setStep] = useState(1);
  const [playing, setPlaying] = useState(false);
  const last = events.length;
  const running = playing && step < last;

  useEffect(() => {
    if (!running) return;
    const timer = setTimeout(() => {
      setStep(step + 1);
    }, 700);
    return () => {
      clearTimeout(timer);
    };
  }, [running, step]);

  const shown = events.slice(0, step);
  const found = diagnosis(shown);
  return (
    <div className="grid gap-6 lg:grid-cols-[1fr_22rem]">
      <Card>
        <CardHeader>
          <CardTitle>Timeline</CardTitle>
        </CardHeader>
        <CardContent>
          <Timeline events={shown} />
        </CardContent>
      </Card>
      <div className="space-y-6">
        <Card>
          <CardContent className="space-y-4">
            <p className="font-mono text-sm" aria-live="polite">
              Step {step} of {last}
            </p>
            <div className="flex flex-wrap gap-2">
              <Button
                variant="secondary"
                disabled={step <= 1}
                onClick={() => {
                  setStep(step - 1);
                }}
              >
                Previous
              </Button>
              <Button
                variant="secondary"
                disabled={step >= last}
                onClick={() => {
                  setStep(step + 1);
                }}
              >
                Next
              </Button>
              <Button
                onClick={() => {
                  if (step >= last) setStep(1);
                  setPlaying(!running);
                }}
              >
                {running ? "Pause" : "Play"}
              </Button>
            </div>
            <div className="flex items-center gap-2 text-sm">
              <span className="text-muted-foreground">State</span>
              <StateBadge state={stateAfter(shown)} />
            </div>
          </CardContent>
        </Card>
        <Card>
          <CardHeader>
            <CardTitle>Diagnosis so far</CardTitle>
          </CardHeader>
          <CardContent className="space-y-2 text-sm">
            {found ? (
              <>
                <p className="font-medium">{found.summary}</p>
                <p>
                  Root cause{" "}
                  <span className="font-mono">{found.root_cause}</span>,{" "}
                  {found.confidence} confidence
                </p>
                <p className="font-mono">
                  {found.proposed_action
                    ? action(found.proposed_action)
                    : "No action proposed"}
                </p>
              </>
            ) : (
              <p className="text-muted-foreground">None yet</p>
            )}
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
