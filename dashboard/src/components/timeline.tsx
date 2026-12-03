import type { IncidentEvent } from "@/api";
import { Badge } from "@/components/ui/badge";
import { actor, time } from "@/format";
import { describe, type Tone } from "@/incident";

const DOT: Record<Tone, string> = {
  person: "bg-sea-green",
  agent: "bg-marigold",
  blocked: "bg-raspberry",
  system: "bg-cerulean",
};

export function Timeline({ events }: { events: IncidentEvent[] }) {
  return (
    <ol aria-label="Timeline" className="space-y-3">
      {events.map((event) => {
        const step = describe(event);
        return (
          <li key={event.id} className="grid grid-cols-[5rem_1fr] gap-3">
            <time
              dateTime={event.at}
              className="pt-0.5 font-mono text-xs text-muted-foreground"
            >
              {time(event.at)}
            </time>
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <span
                  aria-hidden
                  className={`size-2 shrink-0 rounded-full ${DOT[step.tone]}`}
                />
                <span className="font-medium">{step.title}</span>
                {step.tone === "blocked" && (
                  <Badge className="bg-raspberry text-white">Blocked</Badge>
                )}
                <span className="text-xs text-muted-foreground">
                  {actor(event.actor)}
                </span>
              </div>
              {step.detail && (
                <p className="mt-1 font-mono text-xs break-words whitespace-pre-wrap text-muted-foreground">
                  {step.detail}
                </p>
              )}
              {step.output && (
                <details className="mt-1 text-xs">
                  <summary className="cursor-pointer text-muted-foreground">
                    Output
                  </summary>
                  <p className="mt-1 font-mono break-words whitespace-pre-wrap text-muted-foreground">
                    {step.output}
                  </p>
                </details>
              )}
            </div>
          </li>
        );
      })}
    </ol>
  );
}
