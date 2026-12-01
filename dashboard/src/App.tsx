import { useQuery } from "@tanstack/react-query";
import { fetchHealth } from "./api";

export function App() {
  return (
    <main className="mx-auto max-w-3xl px-6 py-12">
      <h1 className="text-3xl font-semibold">IncidentMesh</h1>
      <p className="mt-1 font-serif text-xl opacity-80">
        Incident response across every monitoring system you run.
      </p>
      <BackendPanel />
    </main>
  );
}

function BackendPanel() {
  const health = useQuery({
    queryKey: ["health"],
    queryFn: fetchHealth,
    refetchInterval: 5000,
    retry: false,
  });

  return (
    <section
      aria-labelledby="backend-heading"
      className="mt-8 rounded-2xl bg-white p-6 dark:bg-black"
    >
      <div className="flex items-center justify-between">
        <h2 id="backend-heading" className="text-lg font-semibold">
          Backend
        </h2>
        {health.isError ? (
          <Pill className="bg-raspberry text-white">Unreachable</Pill>
        ) : health.data ? (
          <Pill className="bg-sea-green text-midnight">Healthy</Pill>
        ) : (
          <Pill className="bg-sea-mist text-midnight">Checking</Pill>
        )}
      </div>
      {health.isError && (
        <p className="mt-4 opacity-80">
          Start it with <code className="font-mono">npm run dev</code>.
        </p>
      )}
      {health.data && !health.isError && (
        <dl className="mt-4 grid grid-cols-[8rem_1fr] gap-y-2">
          <dt className="opacity-70">Profile</dt>
          <dd className="font-mono">{health.data.profile}</dd>
          <dt className="opacity-70">Sources</dt>
          <dd className="flex flex-wrap gap-2">
            {health.data.sources.map((source) => (
              <span
                key={source}
                className="rounded-md bg-page px-2 font-mono text-sm dark:bg-page-dark"
              >
                {source}
              </span>
            ))}
          </dd>
        </dl>
      )}
    </section>
  );
}

function Pill({
  className,
  children,
}: {
  className: string;
  children: string;
}) {
  return (
    <span
      className={`rounded-full px-3 py-0.5 text-sm font-medium ${className}`}
    >
      {children}
    </span>
  );
}
