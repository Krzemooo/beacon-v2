import { useQuery, useQueryClient } from "@tanstack/react-query";
import { kbApi } from "./api/kb";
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
