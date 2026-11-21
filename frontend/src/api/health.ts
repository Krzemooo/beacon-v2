// Mirrors backend/src/beacon/api/health.py::HealthResponse.
// Phase 1 replaces hand-written types like this with ones generated from the
// backend's OpenAPI schema, so the two cannot drift apart.
export type Health = {
  status: "ok" | "degraded";
  database: "ok" | "unreachable";
  version: string;
};

export async function fetchHealth(signal?: AbortSignal): Promise<Health> {
  const response = await fetch("/api/health", { signal });
  // 503 still carries a valid body ("degraded"), so only a missing or
  // non-JSON body is treated as an error.
  if (!response.ok && response.status !== 503) {
    throw new Error(`health check failed: HTTP ${response.status}`);
  }
  return (await response.json()) as Health;
}
