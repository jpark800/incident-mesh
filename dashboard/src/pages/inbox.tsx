import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router";
import { useActingAs } from "@/acting-as";
import { api, type Page } from "@/api";
import { Loading, PageTitle, StateBadge } from "@/components/status";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { dateTime } from "@/format";

export function InboxPage() {
  const pages = useQuery({
    queryKey: ["inbox"],
    queryFn: api.inbox,
    refetchInterval: 2000,
  });
  return (
    <div>
      <PageTitle title="On-call inbox">
        Every page, whether or not Slack is set up. The newest is first.
      </PageTitle>
      {pages.data ? (
        pages.data.length === 0 ? (
          <p className="text-muted-foreground">Nobody has been paged yet.</p>
        ) : (
          <ul aria-label="Pages" className="space-y-3">
            {pages.data.map((page) => (
              <PageItem key={page.id} page={page} />
            ))}
          </ul>
        )
      ) : (
        <Loading error={pages.error} />
      )}
    </div>
  );
}

function PageItem({ page }: { page: Page }) {
  const { name } = useActingAs();
  const client = useQueryClient();
  const acknowledge = useMutation({
    mutationFn: (actor: string) =>
      api.decide(page.incident.id, "acknowledge", actor),
    onSettled: () => client.invalidateQueries({ queryKey: ["inbox"] }),
  });
  return (
    <li>
      <Card className="py-4">
        <CardContent className="flex flex-wrap items-center gap-x-6 gap-y-2">
          <time
            dateTime={page.at}
            className="w-28 font-mono text-xs text-muted-foreground"
          >
            {dateTime(page.at)}
          </time>
          <div className="min-w-0 flex-1">
            <p className="font-medium">
              {page.to ? `Paged ${page.to}` : "Paged with nobody on the roster"}
            </p>
            <Link
              className="text-sm underline-offset-4 hover:underline"
              to={`/incidents/${page.incident.id}`}
            >
              {page.incident.title}
            </Link>{" "}
            <span className="font-mono text-xs text-muted-foreground">
              {page.incident.id}
            </span>
          </div>
          <StateBadge state={page.incident.state} />
          {page.incident.state === "open" && name !== null && (
            <Button
              variant="secondary"
              disabled={acknowledge.isPending}
              onClick={() => {
                acknowledge.mutate(name);
              }}
            >
              Acknowledge
            </Button>
          )}
          {acknowledge.error && (
            <p role="alert" className="w-full text-sm text-raspberry-text">
              {acknowledge.error.message}
            </p>
          )}
        </CardContent>
      </Card>
    </li>
  );
}
