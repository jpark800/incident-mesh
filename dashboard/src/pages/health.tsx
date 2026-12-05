import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router";
import { api, type HealthCheck } from "@/api";
import { Loading, PageTitle } from "@/components/status";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent } from "@/components/ui/card";
import { dateTime } from "@/format";

const STATUS: Record<HealthCheck["status"], [string, string]> = {
  ok: ["OK", "bg-sea-green text-midnight"],
  attention: ["Needs attention", "bg-raspberry text-white"],
  idle: [
    "Nothing yet",
    "bg-sea-mist text-midnight dark:bg-secondary dark:text-secondary-foreground",
  ],
};

export function HealthPage() {
  const report = useQuery({
    queryKey: ["health-report"],
    queryFn: api.healthReport,
    refetchInterval: 15000,
  });
  return (
    <div>
      <PageTitle title="Health">
        What intake, each source, the agent, Slack and the dead-letter queues
        last did, from the recent incidents' event logs.
      </PageTitle>
      {report.data ? (
        <>
          <Card>
            <CardContent>
              <ul className="divide-y">
                {report.data.checks.map((check) => (
                  <Row key={`${check.kind}-${check.name}`} check={check} />
                ))}
              </ul>
            </CardContent>
          </Card>
          <p className="mt-3 text-sm text-muted-foreground">
            Checked {dateTime(report.data.checked_at)}.
          </p>
        </>
      ) : (
        <Loading error={report.error} />
      )}
    </div>
  );
}

function Row({ check }: { check: HealthCheck }) {
  const [text, style] = STATUS[check.status];
  return (
    <li className="grid gap-x-6 gap-y-1 py-3 sm:grid-cols-[12rem_9rem_1fr]">
      <span className="font-medium">{check.name}</span>
      <span>
        <Badge className={style}>{text}</Badge>
      </span>
      <div className="text-sm">
        <p>{check.detail}</p>
        {(check.last_at !== null || check.incidents.length > 0) && (
          <p className="mt-1 text-muted-foreground">
            {check.last_at !== null && `Last ${dateTime(check.last_at)}. `}
            {check.incidents.map((id, index) => (
              <span key={id}>
                {index > 0 && ", "}
                <Link
                  to={`/incidents/${id}`}
                  className="font-mono underline hover:no-underline"
                >
                  {id}
                </Link>
              </span>
            ))}
          </p>
        )}
      </div>
    </li>
  );
}
