import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, type SessionSummary } from "./api/client";
import { sessionsKey } from "./queries";
import { applySessionUpdate } from "./sessions";

// One session with its recent events. Under ["sessions"], so everything that
// invalidates the sessions (the stream's hello/resync, a project change)
// refreshes an open session page too. "detail" keeps it apart from
// ["sessions", "project", slug].
export const sessionKey = (sessionId: string) => ["sessions", "detail", sessionId] as const;

export function useSession(sessionId: string) {
  return useQuery({ queryKey: sessionKey(sessionId), queryFn: () => api.session(sessionId) });
}

/**
 * Ack a session's alert. `seen` is the timestamp the panel displayed: the
 * server silences only events up to it, never one that arrived meanwhile.
 * The same mutation serves the monitor, the Needs you list and the session
 * page, so an Ack in one shows in all of them.
 */
export function useAckSession() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ sessionId, seen }: { sessionId: string; seen: string }) =>
      api.ack(sessionId, seen),
    onSuccess: (updated: SessionSummary) => {
      // In place: an Ack must not move the row away from under the pointer.
      queryClient.setQueryData<SessionSummary[]>(sessionsKey, (current) =>
        applySessionUpdate(current ?? [], updated, { inPlace: true }),
      );
      void queryClient.invalidateQueries({ queryKey: sessionKey(updated.session_id) });
    },
  });
}
