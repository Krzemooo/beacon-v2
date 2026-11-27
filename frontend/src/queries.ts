import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { AUDIT_PAGE, api } from "./api/client";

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

// Keys are hierarchical: invalidating ["projects"] also refreshes every
// ["projects", slug], and invalidating ["sessions"] also reaches the
// per-project lists ["sessions", "project", slug].
export const projectsKey = ["projects"] as const;
export const projectKey = (slug: string) => ["projects", slug] as const;
export const unassignedKey = ["repos", "unassigned"] as const;
export const projectSessionsKey = (slug: string) => ["sessions", "project", slug] as const;
export const auditKey = ["audit"] as const;

export function useProjects() {
  return useQuery({ queryKey: projectsKey, queryFn: api.projects });
}

export function useUnassignedRepos() {
  return useQuery({ queryKey: unassignedKey, queryFn: api.unassignedRepos });
}

export function useProject(slug: string) {
  return useQuery({
    queryKey: projectKey(slug),
    queryFn: () => api.project(slug),
  });
}

export function useProjectSessions(slug: string) {
  return useQuery({
    queryKey: projectSessionsKey(slug),
    queryFn: () => api.projectSessions(slug),
    refetchInterval: REFRESH_MS,
  });
}

/** After anything that moves sessions between projects or changes a project. */
export function useRefreshProjects() {
  const queryClient = useQueryClient();
  return () =>
    Promise.all([
      queryClient.invalidateQueries({ queryKey: projectsKey }),
      queryClient.invalidateQueries({ queryKey: unassignedKey }),
      queryClient.invalidateQueries({ queryKey: sessionsKey }),
      queryClient.invalidateQueries({ queryKey: auditKey }),
    ]);
}

/** The audit log, newest first, one page per "Load older". */
export function useAudit() {
  return useInfiniteQuery({
    queryKey: auditKey,
    // `pageParam` is the smallest id seen so far; undefined for the first page.
    queryFn: ({ pageParam }) => api.audit(pageParam),
    initialPageParam: undefined as number | undefined,
    // A short page means there is nothing older.
    getNextPageParam: (last) => (last.length < AUDIT_PAGE ? undefined : last[last.length - 1].id),
  });
}
