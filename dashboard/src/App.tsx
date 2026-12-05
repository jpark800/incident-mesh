import { useQuery } from "@tanstack/react-query";
import type { User } from "oidc-client-ts";
import type { ReactNode } from "react";
import { AuthProvider } from "react-oidc-context";
import {
  Link,
  NavLink,
  Route,
  Routes,
  useLocation,
  useNavigate,
} from "react-router";
import { choose, useActingAs } from "./acting-as";
import { api } from "./api";
import { authManager, useSession } from "./auth";
import { Button } from "./components/ui/button";
import { ArchitecturePage } from "./pages/architecture";
import { EvalsPage } from "./pages/evals";
import { HealthPage } from "./pages/health";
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
    <SignIn>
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
            <Identity />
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
          <Route path="/health" element={<HealthPage />} />
          <Route path="/auth/callback" element={<SignInCallback />} />
          <Route path="*" element={<p>There is no page here.</p>} />
        </Routes>
      </main>
    </SignIn>
  );
}

/** With auth on, the OIDC client around the app (#142). It finishes a sign-in when managed login
 * sends the person back, then returns them to the page they signed in from. */
function SignIn({ children }: { children: ReactNode }) {
  const manager = useQuery({
    queryKey: ["auth"],
    queryFn: authManager,
    staleTime: Infinity,
  });
  const navigate = useNavigate();
  if (manager.isPending) return null;
  if (!manager.data) return children;
  return (
    <AuthProvider
      userManager={manager.data}
      onSigninCallback={(user: User | undefined) => {
        const state = user?.state as { returnTo?: string } | undefined;
        void navigate(state?.returnTo ?? "/", { replace: true });
      }}
    >
      {children}
    </AuthProvider>
  );
}

/** Who acts: with auth on, the signed-in person (#142); locally, the roster member picked. */
function Identity() {
  const session = useSession();
  const location = useLocation();
  if (!session.enabled) return <ActingAs />;
  if (session.email === null)
    return (
      <Button
        size="sm"
        onClick={() => {
          session.signIn(location.pathname + location.search);
        }}
      >
        Sign in
      </Button>
    );
  return (
    <span className="flex items-center gap-2">
      <span className="text-muted-foreground">
        Signed in as {session.email}
      </span>
      <Button size="sm" variant="secondary" onClick={session.signOut}>
        Sign out
      </Button>
    </span>
  );
}

/** Where managed login sends people back. The provider finishes the sign-in and moves on. */
function SignInCallback() {
  const session = useSession();
  if (!session.enabled) return <p>Sign-in is off here.</p>;
  return (
    <p role="status">
      {session.error
        ? `Sign-in didn't finish: ${session.error} Try signing in again.`
        : "Signing you in…"}
    </p>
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
    <Link
      to="/health"
      role="status"
      title={
        health.data ? `Sources: ${health.data.sources.join(", ")}` : undefined
      }
      className={`rounded-full px-3 py-0.5 font-medium hover:underline ${style}`}
    >
      {text}
    </Link>
  );
}
