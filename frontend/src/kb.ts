import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { kbApi, type MemoryKind } from "./api/kb";
import { auditKey } from "./queries";

// Everything under ["kb"]: a `kb` frame from the stream (no page content,
// just "something changed") invalidates the lot.
export const kbKey = ["kb"] as const;
export const kbStatusKey = ["kb", "status"] as const;
export const projectKbKey = (slug: string) => ["kb", "project", slug] as const;

export function useKbStatus() {
  return useQuery({ queryKey: kbStatusKey, queryFn: kbApi.status });
}

export const projectKnowledgeKey = (slug: string) => ["kb", "knowledge", slug] as const;
export const knowledgePageKey = (slug: string, path: string) =>
  ["kb", "knowledge", slug, "page", path] as const;

export function useProjectKnowledge(slug: string) {
  return useQuery({
    queryKey: projectKnowledgeKey(slug),
    queryFn: () => kbApi.knowledge(slug),
  });
}

export function useKnowledgePage(slug: string, path: string) {
  return useQuery({
    queryKey: knowledgePageKey(slug, path),
    queryFn: () => kbApi.knowledgePage(slug, path),
  });
}

// The retrieval memory sits under the project's knowledge key too, so a `kb`
// frame re-reads it along with the shared pages.
export const knowledgeInventoryKey = (slug: string) =>
  ["kb", "knowledge", slug, "inventory"] as const;

/** How far back the memory list reaches. */
export type Since = "any" | "day" | "week";

/** The memory list's filters as the panel holds them. */
export interface MemoryFilters {
  kinds: readonly MemoryKind[];
  // true: only what search skips; false: only what it finds; null: both.
  skipped: boolean | null;
  // true: embedded; false: waiting for the worker; null: both.
  embedded: boolean | null;
  since: Since;
}

export const NO_FILTERS: MemoryFilters = {
  kinds: [],
  skipped: null,
  embedded: null,
  since: "any",
};

const SINCE_MS: Record<Exclude<Since, "any">, number> = {
  day: 24 * 60 * 60 * 1000,
  week: 7 * 24 * 60 * 60 * 1000,
};

/** The ISO time a range starts at, counted back from `now`; null for "any". */
export function sinceIso(since: Since, now: number = Date.now()): string | null {
  return since === "any" ? null : new Date(now - SINCE_MS[since]).toISOString();
}

// The filters (with the range's name, not its time) are in the key, so the
// same filters share a cache entry and the time is taken when the page is read.
export const memoryKey = (slug: string, filters: MemoryFilters) =>
  ["kb", "knowledge", slug, "memory", filters] as const;
export const memorySearchKey = (slug: string, q: string, kinds: readonly MemoryKind[]) =>
  ["kb", "knowledge", slug, "memory-search", q, kinds] as const;
export const memoryChunkKey = (slug: string, id: number) =>
  ["kb", "knowledge", slug, "memory-chunk", id] as const;

export function useKnowledgeInventory(slug: string) {
  return useQuery({
    queryKey: knowledgeInventoryKey(slug),
    queryFn: () => kbApi.inventory(slug),
  });
}

/** The project's chunks that pass `filters`, newest first, one page per "Load more". */
export function useMemory(slug: string, filters: MemoryFilters, enabled = true) {
  return useInfiniteQuery({
    queryKey: memoryKey(slug, filters),
    // `pageParam` is the previous page's `next_before`; undefined for the newest page.
    queryFn: ({ pageParam }) =>
      kbApi.memory(slug, { ...filters, since: sinceIso(filters.since) }, pageParam),
    initialPageParam: undefined as number | undefined,
    getNextPageParam: (last) => last.next_before ?? undefined,
    enabled,
  });
}

/**
 * What the chat's search finds for `q` (null: no search yet) in the given
 * kinds (none: every kind). A read, so a query, though it is sent as POST.
 */
export function useMemorySearch(slug: string, q: string | null, kinds: readonly MemoryKind[]) {
  return useQuery({
    queryKey: memorySearchKey(slug, q ?? "", kinds),
    queryFn: () => kbApi.searchMemory(slug, q ?? "", kinds.length > 0 ? kinds : null),
    enabled: q !== null,
  });
}

export function useMemoryChunk(slug: string, id: number) {
  return useQuery({
    queryKey: memoryChunkKey(slug, id),
    queryFn: () => kbApi.memoryChunk(slug, id),
  });
}

export function useProjectKb(slug: string) {
  return useQuery({
    queryKey: projectKbKey(slug),
    queryFn: () => kbApi.project(slug),
  });
}

/** After a KB action from the panel: every KB query and the audit log. */
export function useRefreshKb() {
  const queryClient = useQueryClient();
  return () =>
    Promise.all([
      queryClient.invalidateQueries({ queryKey: kbKey }),
      queryClient.invalidateQueries({ queryKey: auditKey }),
    ]);
}
