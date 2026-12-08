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
export const memoryKey = (slug: string, kind: MemoryKind | null) =>
  ["kb", "knowledge", slug, "memory", kind] as const;
export const memoryChunkKey = (slug: string, id: number) =>
  ["kb", "knowledge", slug, "memory-chunk", id] as const;

export function useKnowledgeInventory(slug: string) {
  return useQuery({
    queryKey: knowledgeInventoryKey(slug),
    queryFn: () => kbApi.inventory(slug),
  });
}

/** The project's chunks of one kind (null: every kind), newest first, one page per "Load more". */
export function useMemory(slug: string, kind: MemoryKind | null) {
  return useInfiniteQuery({
    queryKey: memoryKey(slug, kind),
    // `pageParam` is the previous page's `next_before`; undefined for the newest page.
    queryFn: ({ pageParam }) => kbApi.memory(slug, kind, pageParam),
    initialPageParam: undefined as number | undefined,
    getNextPageParam: (last) => last.next_before ?? undefined,
  });
}

export function useMemoryChunk(slug: string, id: number) {
  return useQuery({
    queryKey: memoryChunkKey(slug, id),
    queryFn: () => kbApi.memoryChunk(slug, id),
  });
}

export function useProjectKb(slug: string) {
  return useQuery({ queryKey: projectKbKey(slug), queryFn: () => kbApi.project(slug) });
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
