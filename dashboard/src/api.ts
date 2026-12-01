export interface Health {
  status: string;
  profile: string;
  sources: string[];
}

export async function fetchHealth(): Promise<Health> {
  const response = await fetch("/api/health");
  if (!response.ok) {
    throw new Error(
      `Health check failed with status ${String(response.status)}`,
    );
  }
  return (await response.json()) as Health;
}
