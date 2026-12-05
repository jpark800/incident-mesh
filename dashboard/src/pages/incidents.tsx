import { useQuery } from "@tanstack/react-query";
import { Link, useLocation } from "react-router";
import { api, type Incident } from "@/api";
import {
  InvestigationBadge,
  Loading,
  PageTitle,
  StateBadge,
} from "@/components/status";
import { Card, CardContent } from "@/components/ui/card";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { dateTime } from "@/format";

export function IncidentsPage() {
  const incidents = useQuery({
    queryKey: ["incidents"],
    queryFn: api.incidents,
    refetchInterval: 2000,
  });
  const launched = (useLocation().state as { launched?: string } | null)
    ?.launched;
  return (
    <div>
      <PageTitle title="Incidents">
        One incident for each outage, however many systems alert on it.
      </PageTitle>
      {launched && (
        <p role="status" className="mb-4 text-sm text-muted-foreground">
          Launched &ldquo;{launched}&rdquo;. Its incident opens here once the
          alarm fires, usually within a minute.
        </p>
      )}
      {incidents.data ? (
        <IncidentTable
          incidents={incidents.data}
          link={(id) => `/incidents/${id}`}
          empty={
            <>
              No incidents yet.{" "}
              <Link className="text-cerulean-text underline" to="/scenarios">
                Launch a scenario
              </Link>{" "}
              to start one.
            </>
          }
        />
      ) : (
        <Loading error={incidents.error} />
      )}
    </div>
  );
}

export function IncidentTable({
  incidents,
  link,
  empty,
}: {
  incidents: Incident[];
  link: (id: string) => string;
  empty: React.ReactNode;
}) {
  return (
    <Card className="py-2">
      <CardContent className="px-2">
        {incidents.length === 0 ? (
          <p className="p-4 text-muted-foreground">{empty}</p>
        ) : (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Incident</TableHead>
                <TableHead>Service</TableHead>
                <TableHead>State</TableHead>
                <TableHead>Investigation</TableHead>
                <TableHead>Sources</TableHead>
                <TableHead>Opened</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {incidents.map((incident) => (
                <TableRow key={incident.id}>
                  <TableCell className="whitespace-normal">
                    <Link
                      className="font-medium underline-offset-4 hover:underline"
                      to={link(incident.id)}
                    >
                      {incident.title}
                    </Link>
                    <p className="font-mono text-xs text-muted-foreground">
                      {incident.id}
                    </p>
                  </TableCell>
                  <TableCell className="font-mono">
                    {incident.service}
                  </TableCell>
                  <TableCell>
                    <StateBadge state={incident.state} />
                  </TableCell>
                  <TableCell>
                    <InvestigationBadge
                      status={incident.investigation_status}
                    />
                  </TableCell>
                  <TableCell className="font-mono text-xs">
                    {[...new Set(incident.alerts.map((a) => a.source))].join(
                      ", ",
                    )}
                  </TableCell>
                  <TableCell className="font-mono text-xs">
                    {dateTime(incident.opened_at)}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </CardContent>
    </Card>
  );
}
