import type { Actor, ProposedAction } from "./api";

export function label(value: string): string {
  const words = value.replaceAll("_", " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}

export function time(iso: string): string {
  return new Date(iso).toLocaleTimeString("en-US", {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  });
}

export function dateTime(iso: string): string {
  return new Date(iso).toLocaleString("en-US", {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
}

export function percent(value: number | null): string {
  return value === null ? "–" : `${String(Math.round(value * 100))}%`;
}

export function number(value: number | null, digits = 1): string {
  return value === null ? "–" : value.toFixed(digits);
}

const dollars = new Intl.NumberFormat("en-US", {
  style: "currency",
  currency: "USD",
});

export function money(value: number | null): string {
  return value === null ? "–" : dollars.format(value);
}

export function action(proposed: ProposedAction): string {
  const params = Object.entries(proposed.params)
    .map(([key, value]) => `${key}=${String(value)}`)
    .join(", ");
  return `${proposed.name}(${params})`;
}

export function actor(who: Actor): string {
  if (who.type === "human") return who.id;
  return who.type === "agent" ? "Agent" : "IncidentMesh";
}
