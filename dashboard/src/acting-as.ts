import { useQuery } from "@tanstack/react-query";
import { useSyncExternalStore } from "react";
import { api, type RosterEntry } from "./api";
import { useSession } from "./auth";

const KEY = "incimesh.acting-as";
const listeners = new Set<() => void>();

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function choose(name: string): void {
  localStorage.setItem(KEY, name);
  listeners.forEach((listener) => {
    listener();
  });
}

/** Who this browser acts as. With auth on, the signed-in person (#142): the roster member with
 * their email, or the email itself; the API decides from their token either way. Locally auth is
 * off, so the person picks who they are; it defaults to the first person on the roster. `nobody`
 * says what to do when there is no one to act as. */
export function useActingAs(): {
  name: string | null;
  roster: RosterEntry[];
  nobody: string;
} {
  const session = useSession();
  const email = session.enabled ? session.email : null;
  const settings = useQuery({
    queryKey: ["settings", email],
    queryFn: api.settings,
    enabled: !session.enabled || email !== null,
  });
  const stored = useSyncExternalStore(subscribe, () =>
    localStorage.getItem(KEY),
  );
  const roster = settings.data?.roster ?? [];
  if (session.enabled) {
    const member = roster.find(
      (person) => person.email?.toLowerCase() === email?.toLowerCase(),
    );
    return { name: member?.name ?? email, roster, nobody: "Sign in first." };
  }
  const name = roster.some((person) => person.name === stored)
    ? stored
    : (roster.at(0)?.name ?? null);
  return { name, roster, nobody: "Add yourself to the roster first." };
}
