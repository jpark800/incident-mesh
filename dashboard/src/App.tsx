import { useQuery } from "@tanstack/react-query";
import { Link, NavLink, Route, Routes } from "react-router";
import { choose, useActingAs } from "./acting-as";
import { api } from "./api";
import { ArchitecturePage } from "./pages/architecture";
import { EvalsPage } from "./pages/evals";
import { InboxPage } from "./pages/inbox";
import { IncidentPage } from "./pages/incident";
import { IncidentsPage } from "./pages/incidents";
import { ReplayPage, ReplaysPage } from "./pages/replays";
import { ScenariosPage } from "./pages/scenarios";
import { SettingsPage } from "./pages/settings";

const NAV: [string, string][] = [
  ["/", "Incidents"],
  ["/inbox", "Inbox"],
  ["/scenarios", "Scenarios"],
  ["/replays", "Replays"],
  ["/evals", "Evals"],
  ["/architecture", "Architecture"],
  ["/settings", "Settings"],
];

export function App() {
  return (
    <>
      <header className="bg-card">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center gap-x-8 gap-y-3 px-6 py-4">
          <Link to="/" className="text-xl font-semibold">
            IncidentMesh
          </Link>
          <nav aria-label="Main" className="flex flex-wrap gap-1">
            {NAV.map(([to, name]) => (
              <NavLink
                key={to}
                to={to}
                end={to === "/"}
                className={({ isActive }) =>
                  `rounded-md px-3 py-1.5 text-sm font-medium ${
                    isActive ? "bg-secondary" : "hover:bg-accent"
                  }`
                }
              >
                {name}
              </NavLink>
            ))}
          </nav>
          <div className="ml-auto flex items-center gap-4 text-sm">
            <ActingAs />
            <Backend />
          </div>
        </div>
      </header>
      <main className="mx-auto max-w-7xl px-6 py-8">
        <Routes>
          <Route path="/" element={<IncidentsPage />} />
          <Route path="/incidents/:id" element={<IncidentPage />} />
          <Route path="/inbox" element={<InboxPage />} />
          <Route path="/scenarios" element={<ScenariosPage />} />
          <Route path="/replays" element={<ReplaysPage />} />
          <Route path="/replays/:id" element={<ReplayPage />} />
          <Route path="/evals" element={<EvalsPage />} />
          <Route path="/architecture" element={<ArchitecturePage />} />
          <Route path="/settings" element={<SettingsPage />} />
          <Route path="*" element={<p>There is no page here.</p>} />
        </Routes>
      </main>
    </>
  );
}

function ActingAs() {
  const { name, roster } = useActingAs();
  if (roster.length === 0) return null;
  return (
    <label className="flex items-center gap-2">
      <span className="text-muted-foreground">Acting as</span>
      <select
        className="rounded-md bg-secondary px-2 py-1"
        value={name ?? ""}
        onChange={(event) => {
          choose(event.target.value);
        }}
      >
        {roster.map((person) => (
          <option key={person.name} value={person.name}>
            {person.name}
          </option>
        ))}
      </select>
    </label>
  );
}

function Backend() {
  const health = useQuery({
    queryKey: ["health"],
    queryFn: api.health,
    refetchInterval: 5000,
    retry: false,
  });
  const [text, style] = health.isError
    ? ["Backend unreachable", "bg-raspberry text-white"]
    : health.data
      ? ["Backend healthy", "bg-sea-green text-midnight"]
      : ["Checking backend", "bg-secondary"];
  return (
    <span
      role="status"
      title={
        health.data ? `Sources: ${health.data.sources.join(", ")}` : undefined
      }
      className={`rounded-full px-3 py-0.5 font-medium ${style}`}
    >
      {text}
    </span>
  );
}
