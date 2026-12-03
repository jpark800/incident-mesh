import { PageTitle } from "@/components/status";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";

type Runs = "Plain code" | "Model" | "Person" | "Source";

const RUNS: Record<Runs, string> = {
  "Plain code": "bg-sea-green text-midnight",
  Model: "bg-marigold text-midnight",
  Person: "bg-coral text-midnight",
  Source: "bg-cerulean text-white",
};

const FLOW: { title: string; runs: Runs; text: string }[] = [
  {
    title: "Alert sources",
    runs: "Source",
    text: "Each monitoring system sends its alerts in, as an AlertEvent. Several can alert on the same outage.",
  },
  {
    title: "Incident lifecycle",
    runs: "Plain code",
    text: "Groups the alerts into one incident, pages the on-call engineer and escalates when nobody acknowledges. It never waits for the model.",
  },
  {
    title: "Investigation",
    runs: "Model",
    text: "Reads metrics, logs, deploys, runbooks and past incidents through read-only MCP tools, then writes a diagnosis and proposes one action.",
  },
  {
    title: "Approval",
    runs: "Person",
    text: "A person on the roster approves the exact action, from the dashboard or Slack. The approval is used once and expires.",
  },
  {
    title: "Execute and verify",
    runs: "Plain code",
    text: "Runs the approved action through a mutating tool, which checks the approval again, then checks that the metrics recovered.",
  },
  {
    title: "Write back",
    runs: "Plain code",
    text: "Stores the resolution, with the engineer's notes, in memory for the next incident, and updates every source through the outbox.",
  },
];

const GUARANTEES = [
  "Nothing changes a system without an approval the policy allows. By default, that is a person on the roster.",
  "The model never sees a mutating tool. Only plain code calls one.",
  "Nobody approves their own proposal.",
  "An approval covers one incident, one action and its exact parameters.",
  "Paging never waits for the model.",
  "Every decision, approval, action and source update is written to the event log, which the dashboard reads.",
];

const SEAMS: [string, string, string][] = [
  [
    "Alert sources",
    "Two simulated sources with different capabilities",
    "CloudWatch and a simulated legacy monitor",
  ],
  [
    "Telemetry and actions",
    "Local MCP servers over scenario data",
    "AgentCore Gateway to Lambda functions",
  ],
  ["Model", "Scripted model, or OpenRouter", "GPT-6 Luna on Bedrock"],
  ["Event log and settings", "SQLite", "DynamoDB"],
  [
    "Memory search",
    "BM25 or local embeddings",
    "Bedrock embeddings with S3 Vectors",
  ],
  [
    "Notifications",
    "Dashboard inbox, Slack optional",
    "Dashboard inbox, Slack",
  ],
];

export function ArchitecturePage() {
  return (
    <div className="space-y-6">
      <PageTitle title="Architecture">
        How an alert becomes a decision, and what holds in every implementation.
      </PageTitle>
      <section aria-label="Flow">
        <ol className="grid gap-4 md:grid-cols-2 lg:grid-cols-3">
          {FLOW.map((step, index) => (
            <li key={step.title}>
              <Card className="h-full py-5">
                <CardContent className="space-y-2">
                  <div className="flex items-center justify-between gap-2">
                    <h2 className="font-semibold">
                      <span className="mr-2 font-mono text-muted-foreground">
                        {index + 1}
                      </span>
                      {step.title}
                    </h2>
                    <Badge className={RUNS[step.runs]}>{step.runs}</Badge>
                  </div>
                  <p className="text-sm">{step.text}</p>
                </CardContent>
              </Card>
            </li>
          ))}
        </ol>
      </section>
      <div className="grid gap-6 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle>Guarantees</CardTitle>
          </CardHeader>
          <CardContent>
            <ul className="list-disc space-y-2 pl-5">
              {GUARANTEES.map((guarantee) => (
                <li key={guarantee}>{guarantee}</li>
              ))}
            </ul>
          </CardContent>
        </Card>
        <Card>
          <CardHeader>
            <CardTitle>Ports and adapters</CardTitle>
          </CardHeader>
          <CardContent>
            <p className="mb-3 text-sm text-muted-foreground">
              The core never imports vendor code. Configuration picks an adapter
              for each seam.
            </p>
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Seam</TableHead>
                  <TableHead>Local</TableHead>
                  <TableHead>AWS</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {SEAMS.map(([seam, local, aws]) => (
                  <TableRow key={seam}>
                    <TableCell className="font-medium whitespace-normal">
                      {seam}
                    </TableCell>
                    <TableCell className="whitespace-normal">{local}</TableCell>
                    <TableCell className="whitespace-normal">{aws}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
