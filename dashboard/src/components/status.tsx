import type { IncidentState, InvestigationStatus } from "@/api";
import { Badge } from "@/components/ui/badge";
import { label } from "@/format";

const QUIET =
  "bg-sea-mist text-midnight dark:bg-secondary dark:text-secondary-foreground";

const STATE: Record<IncidentState, string> = {
  open: "bg-raspberry text-white",
  acknowledged: "bg-marigold text-midnight",
  mitigating: "bg-cerulean text-white",
  resolved: "bg-sea-green text-midnight",
  closed: QUIET,
};

const INVESTIGATION: Record<InvestigationStatus, string> = {
  running: "bg-cerulean text-white",
  awaiting_decision: "bg-marigold text-midnight",
  done: "bg-sea-green text-midnight",
  failed: "bg-raspberry text-white",
};

export function StateBadge({ state }: { state: IncidentState }) {
  return <Badge className={STATE[state]}>{label(state)}</Badge>;
}

export function InvestigationBadge({
  status,
}: {
  status: InvestigationStatus | null;
}) {
  return (
    <Badge className={status ? INVESTIGATION[status] : QUIET}>
      {status ? label(status) : "Not started"}
    </Badge>
  );
}

export function PageTitle({
  title,
  children,
}: {
  title: string;
  children?: React.ReactNode;
}) {
  return (
    <div className="mb-6">
      <h1 className="text-3xl font-semibold">{title}</h1>
      {children && <p className="mt-1 text-muted-foreground">{children}</p>}
    </div>
  );
}

export function Loading({ error }: { error: Error | null }) {
  return (
    <p role={error ? "alert" : "status"} className="text-muted-foreground">
      {error ? `Could not load: ${error.message}` : "Loading"}
    </p>
  );
}
