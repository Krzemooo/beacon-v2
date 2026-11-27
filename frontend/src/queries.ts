import { useQuery } from "@tanstack/react-query";
import { api } from "./api/client";

// Query keys name the cached data. TanStack Query stores each result under its
// key, so every component that asks for ["sessions"] shares one copy, and
// `setQueryData(["sessions"], ...)` or `invalidateQueries(...)` reach all of them.
export const sessionsKey = ["sessions"] as const;
export const machinesKey = ["machines"] as const;

// The stream only reports changes. Staleness changes with nothing happening
// (a machine just goes quiet), so the list is also re-read on this interval.
const REFRESH_MS = 30_000;

export function useSessions() {
  return useQuery({
    queryKey: sessionsKey,
    queryFn: api.sessions,
    refetchInterval: REFRESH_MS,
  });
}

export function useMachines() {
  return useQuery({ queryKey: machinesKey, queryFn: api.machines });
}
