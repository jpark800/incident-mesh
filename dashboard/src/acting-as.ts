import { useQuery } from "@tanstack/react-query";
import { useSyncExternalStore } from "react";
import { api, type RosterEntry } from "./api";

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

/** The roster member this browser acts as. Auth is off locally, so the person picks who they
 * are; it defaults to the first person on the roster. */
export function useActingAs(): { name: string | null; roster: RosterEntry[] } {
  const settings = useQuery({ queryKey: ["settings"], queryFn: api.settings });
  const stored = useSyncExternalStore(subscribe, () =>
    localStorage.getItem(KEY),
  );
  const roster = settings.data?.roster ?? [];
  const name = roster.some((person) => person.name === stored)
    ? stored
    : (roster.at(0)?.name ?? null);
  return { name, roster };
}
