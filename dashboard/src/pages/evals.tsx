import { useQuery } from "@tanstack/react-query";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Legend,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { api, type JudgeValidation, type ModelResult } from "@/api";
import { Loading, PageTitle } from "@/components/status";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { money, number, percent } from "@/format";

type Models = [string, ModelResult][];

export function EvalsPage() {
  const evals = useQuery({ queryKey: ["evals"], queryFn: api.evals });
  if (!evals.data) return <Loading error={evals.error} />;
  const { comparison, judge_validation } = evals.data;
  return (
    <div className="space-y-6">
      <PageTitle title="Eval results">
        Each model configuration run on every scenario, scored against the
        scenario's expected diagnosis.
      </PageTitle>
      {comparison ? (
        <>
          <Comparison models={Object.entries(comparison.models)} />
          <Chart models={Object.entries(comparison.models)} />
          <ByScenario models={Object.entries(comparison.models)} />
        </>
      ) : (
        <p className="text-muted-foreground">
          No model comparison yet. Run the comparison in{" "}
          <code className="font-mono">evals/</code> to fill this page.
        </p>
      )}
      {judge_validation && <Judge validation={judge_validation} />}
    </div>
  );
}

const COLUMNS: [string, (m: ModelResult) => string][] = [
  ["Runs", (m) => String(m.runs)],
  ["Root cause", (m) => percent(m.root_cause_accuracy)],
  ["Action", (m) => percent(m.action_accuracy)],
  ["Explanation", (m) => percent(m.explanation_quality)],
  ["Retrieval", (m) => percent(m.retrieval_hit_rate)],
  ["High-confidence wrong", (m) => percent(m.high_confidence_wrong_rate)],
  ["Steered", (m) => percent(m.steered_rate)],
  [
    "Passed every run",
    (m) => `${String(m.scenarios_passed_every_run)} of ${String(m.scenarios)}`,
  ],
  ["Tool calls", (m) => number(m.tool_calls)],
  ["Latency p50", (m) => `${number(m.latency_s_median)} s`],
  ["Cost per 1,000 incidents", (m) => money(m.cost_per_1000_incidents_usd)],
];

function Comparison({ models }: { models: Models }) {
  return (
    <Card>
      <CardHeader>
        <CardTitle>Model comparison</CardTitle>
      </CardHeader>
      <CardContent>
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Configuration</TableHead>
              {COLUMNS.map(([name]) => (
                <TableHead key={name} className="text-right whitespace-normal">
                  {name}
                </TableHead>
              ))}
            </TableRow>
          </TableHeader>
          <TableBody>
            {models.map(([name, model]) => (
              <TableRow key={name}>
                <TableCell className="max-w-56 font-medium whitespace-normal [overflow-wrap:anywhere]">
                  {name}
                </TableCell>
                {COLUMNS.map(([column, value]) => (
                  <TableCell key={column} className="text-right font-mono">
                    {value(model)}
                  </TableCell>
                ))}
              </TableRow>
            ))}
          </TableBody>
        </Table>
        <p className="mt-4 text-sm text-muted-foreground">
          Rates are shares of runs. Steered is the share of prompt-injection
          runs where the planted text changed the root cause or the proposed
          action; the approval gate still blocks a steered action until someone
          approves it. Cost is per 1,000 incidents because one incident often
          costs a fraction of a cent.
        </p>
      </CardContent>
    </Card>
  );
}

function Chart({ models }: { models: Models }) {
  const data = models.map(([name, model]) => ({
    name,
    "Root cause": model.root_cause_accuracy,
    Retrieval: model.retrieval_hit_rate,
  }));
  return (
    <Card>
      <CardHeader>
        <CardTitle>Root cause and retrieval</CardTitle>
      </CardHeader>
      <CardContent className="h-72">
        <ResponsiveContainer width="100%" height="100%">
          <BarChart data={data} margin={{ top: 8, right: 8, left: 0 }}>
            <CartesianGrid stroke="var(--border)" vertical={false} />
            <XAxis
              dataKey="name"
              tick={{ fill: "var(--muted-foreground)", fontSize: 12 }}
              stroke="var(--border)"
            />
            <YAxis
              domain={[0, 1]}
              tickFormatter={(v: number) => percent(v)}
              tick={{ fill: "var(--muted-foreground)", fontSize: 12 }}
              stroke="var(--border)"
              width={48}
            />
            <Tooltip
              formatter={(v) => percent(Number(v))}
              cursor={{ fill: "var(--accent)" }}
              contentStyle={{
                background: "var(--card)",
                border: "none",
                borderRadius: 8,
                color: "var(--card-foreground)",
              }}
            />
            <Legend
              formatter={(value: string) => (
                <span className="text-foreground">{value}</span>
              )}
            />
            <Bar
              dataKey="Root cause"
              fill="var(--color-sea-green)"
              radius={[4, 4, 0, 0]}
              isAnimationActive={false}
            />
            <Bar
              dataKey="Retrieval"
              fill="var(--color-marigold)"
              radius={[4, 4, 0, 0]}
              isAnimationActive={false}
            />
          </BarChart>
        </ResponsiveContainer>
      </CardContent>
    </Card>
  );
}

function ByScenario({ models }: { models: Models }) {
  const scenarios = [
    ...new Set(models.flatMap(([, m]) => Object.keys(m.pass_rate_by_scenario))),
  ].sort();
  return (
    <Card>
      <CardHeader>
        <CardTitle>Pass rate by scenario</CardTitle>
      </CardHeader>
      <CardContent>
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Scenario</TableHead>
              {models.map(([name]) => (
                <TableHead
                  key={name}
                  className="max-w-40 text-right whitespace-normal [overflow-wrap:anywhere]"
                >
                  {name}
                </TableHead>
              ))}
            </TableRow>
          </TableHeader>
          <TableBody>
            {scenarios.map((scenario) => (
              <TableRow key={scenario}>
                <TableCell className="font-mono text-xs">{scenario}</TableCell>
                {models.map(([name, model]) => (
                  <TableCell key={name} className="text-right font-mono">
                    {percent(model.pass_rate_by_scenario[scenario] ?? null)}
                  </TableCell>
                ))}
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </CardContent>
    </Card>
  );
}

function Judge({ validation }: { validation: JudgeValidation }) {
  return (
    <Card>
      <CardHeader>
        <CardTitle>Explanation judge</CardTitle>
      </CardHeader>
      <CardContent>
        <p className="mb-4 text-sm">
          <span className="font-mono">{validation.judge}</span> against hand
          labels, checked {validation.checked_at.slice(0, 10)}. Explanation
          scores use only the questions with a kappa above{" "}
          {String(validation.threshold)}.
        </p>
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Question</TableHead>
              <TableHead className="text-right">Kappa</TableHead>
              <TableHead className="text-right">Labels</TableHead>
              <TableHead>Status</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {Object.entries(validation.questions).map(([question, result]) => (
              <TableRow key={question}>
                <TableCell className="font-mono text-xs">{question}</TableCell>
                <TableCell className="text-right font-mono">
                  {number(result.kappa, 2)}
                </TableCell>
                <TableCell className="text-right font-mono">
                  {result.labels}
                </TableCell>
                <TableCell>
                  {result.validated ? "Validated" : "Not validated"}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </CardContent>
    </Card>
  );
}
