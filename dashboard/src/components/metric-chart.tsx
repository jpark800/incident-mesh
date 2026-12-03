import {
  CartesianGrid,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import type { MetricSeries } from "@/api";
import { time } from "@/format";

const AXIS = { fill: "var(--muted-foreground)", fontSize: 12 };

export function MetricChart({ series }: { series: MetricSeries }) {
  return (
    <figure>
      <figcaption className="mb-2 text-sm">
        <span className="font-mono">{series.source}</span> {series.metric},
        alerting above{" "}
        <span className="font-mono">{String(series.threshold)}</span>
      </figcaption>
      <div className="h-56">
        <ResponsiveContainer width="100%" height="100%">
          <LineChart
            data={series.points}
            margin={{ top: 8, right: 16, bottom: 0, left: 0 }}
          >
            <CartesianGrid stroke="var(--border)" vertical={false} />
            <XAxis
              dataKey="at"
              tickFormatter={time}
              tick={AXIS}
              stroke="var(--border)"
              minTickGap={40}
            />
            <YAxis tick={AXIS} stroke="var(--border)" width={48} />
            <Tooltip
              labelFormatter={(at) => (typeof at === "string" ? time(at) : "")}
              contentStyle={{
                background: "var(--card)",
                border: "none",
                borderRadius: 8,
                color: "var(--card-foreground)",
              }}
            />
            <ReferenceLine
              y={series.threshold}
              stroke="var(--color-raspberry)"
              strokeDasharray="4 4"
            />
            <Line
              type="monotone"
              dataKey="value"
              name={series.metric}
              stroke="var(--color-cerulean)"
              strokeWidth={2}
              dot={false}
              isAnimationActive={false}
            />
          </LineChart>
        </ResponsiveContainer>
      </div>
    </figure>
  );
}
