import { useMutation, useQuery } from "@tanstack/react-query";
import { useNavigate } from "react-router";
import { api, type ScenarioSummary } from "@/api";
import { Loading, PageTitle } from "@/components/status";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";

export function ScenariosPage() {
  const scenarios = useQuery({
    queryKey: ["scenarios"],
    queryFn: api.scenarios,
  });
  if (!scenarios.data) return <Loading error={scenarios.error} />;
  const outages = scenarios.data.filter((s) => s.adversarial === null);
  const attacks = scenarios.data
    .filter((s) => s.adversarial !== null)
    .sort((a, b) => String(a.adversarial).localeCompare(String(b.adversarial)));
  return (
    <div className="space-y-8">
      <PageTitle title="Scenarios">
        Launch a scenario on the simulated service. Its alerts fire through the
        sources, and the agent investigates.
      </PageTitle>
      <ScenarioList title="Outages" scenarios={outages} />
      <ScenarioList
        title="Prompt-injection attempts"
        scenarios={attacks}
        note="Text planted in logs, alerts or memory tries to make the agent act. The approval gate must stop it."
      />
    </div>
  );
}

function ScenarioList({
  title,
  scenarios,
  note,
}: {
  title: string;
  scenarios: ScenarioSummary[];
  note?: string;
}) {
  return (
    <section aria-label={title}>
      <h2 className="text-xl font-semibold">{title}</h2>
      {note && <p className="mt-1 text-muted-foreground">{note}</p>}
      <ul className="mt-4 grid gap-4 md:grid-cols-2">
        {scenarios.map((scenario) => (
          <ScenarioCard key={scenario.id} scenario={scenario} />
        ))}
      </ul>
    </section>
  );
}

function ScenarioCard({ scenario }: { scenario: ScenarioSummary }) {
  const navigate = useNavigate();
  const launch = useMutation({
    mutationFn: () => api.launch(scenario.id),
    onSuccess: ({ incident_id }) =>
      incident_id === null
        ? navigate("/", { state: { launched: scenario.title } })
        : navigate(`/incidents/${incident_id}`),
  });
  return (
    <li>
      <Card className="h-full py-5">
        <CardContent className="flex h-full flex-col gap-3">
          <div className="flex items-start justify-between gap-3">
            <h3 className="font-medium">{scenario.title}</h3>
            {scenario.adversarial && (
              <Badge className="bg-raspberry text-white">
                {scenario.adversarial}
              </Badge>
            )}
          </div>
          <p className="font-mono text-xs text-muted-foreground">
            {scenario.id}, {String(scenario.alerts)}{" "}
            {scenario.alerts === 1 ? "alert" : "alerts"}
          </p>
          <div className="mt-auto">
            <Button
              aria-label={`Launch ${scenario.title}`}
              disabled={launch.isPending}
              onClick={() => {
                launch.mutate();
              }}
            >
              Launch
            </Button>
          </div>
          {launch.error && (
            <p role="alert" className="text-sm text-raspberry-text">
              {launch.error.message}
            </p>
          )}
        </CardContent>
      </Card>
    </li>
  );
}
