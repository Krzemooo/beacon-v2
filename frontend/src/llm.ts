import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { llmApi } from "./api/llm";

// Everything under ["llm"]. Nothing here is fed by the live stream: Phoenix is
// polled only when the tab opens or "Refresh" is pressed.
export const llmKey = ["llm"] as const;
export const llmStatusKey = ["llm", "status"] as const;
export const llmCallsKey = ["llm", "calls"] as const;
export const llmCallKey = (spanId: string) => ["llm", "call", spanId] as const;

export function useLlmStatus() {
  return useQuery({ queryKey: llmStatusKey, queryFn: llmApi.status });
}

/** The traced calls, newest first, one page per "Load older". */
export function useLlmCalls() {
  return useInfiniteQuery({
    queryKey: llmCallsKey,
    // `pageParam` is the previous page's cursor; undefined for the newest page.
    queryFn: ({ pageParam }) => llmApi.calls(pageParam),
    initialPageParam: undefined as string | undefined,
    // The server says when there is nothing older (no cursor).
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
}

/**
 * One call with its prompt and answer. A finished call does not change, so it
 * stays cached for the session: closing a row and opening it again is free.
 */
export function useLlmCall(spanId: string) {
  return useQuery({
    queryKey: llmCallKey(spanId),
    queryFn: () => llmApi.call(spanId),
    staleTime: Infinity,
  });
}

/** "Refresh": read the status and the newest calls again. */
export function useRefreshLlm() {
  const queryClient = useQueryClient();
  return () =>
    Promise.all([
      queryClient.invalidateQueries({ queryKey: llmStatusKey }),
      queryClient.invalidateQueries({ queryKey: llmCallsKey }),
    ]);
}
