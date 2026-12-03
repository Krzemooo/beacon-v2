import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, type SessionMessage, type SessionStatus } from "./api/client";

// Replies the operator sent to a session. A key of its own (not under
// ["sessions"]): a `session` frame on every event must not re-read them. A
// `session_message` frame from the stream invalidates the whole prefix, and
// only the lists on screen are re-read.
export const sessionMessagesKey = ["session-messages"] as const;
export const sessionMessagesOf = (sessionId: string) => ["session-messages", sessionId] as const;

// The stream announces every change, so this is only the fallback for a
// dropped frame; it runs only while a reply is still waiting.
const PENDING_REFRESH_MS = 15_000;

/** The server's limit on one reply, in characters (code points, as Python counts them). */
export const MAX_REPLY_CHARS = 4000;
/** The counter appears when this few characters are left. */
export const REMAINING_SHOWN_AT = 400;

/** Characters as the server counts them: an emoji is one, not two UTF-16 units. */
export function replyLength(text: string): number {
  return [...text].length;
}

export function hasPending(messages: SessionMessage[] | undefined): boolean {
  return messages?.some((m) => m.status === "pending") ?? false;
}

export function useSessionMessages(sessionId: string) {
  return useQuery({
    queryKey: sessionMessagesOf(sessionId),
    queryFn: () => api.sessionMessages(sessionId),
    refetchInterval: (query) => (hasPending(query.state.data) ? PENDING_REFRESH_MS : false),
  });
}

/** Put one message into the cached list (newest first), replacing the same id. */
function upsert(current: SessionMessage[] | undefined, message: SessionMessage): SessionMessage[] {
  const rest = (current ?? []).filter((m) => m.message_id !== message.message_id);
  const at = rest.findIndex((m) => Date.parse(m.created_at) < Date.parse(message.created_at));
  return at === -1 ? [...rest, message] : [...rest.slice(0, at), message, ...rest.slice(at)];
}

export function useSendSessionMessage(sessionId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (text: string) => api.sendSessionMessage(sessionId, text),
    onSuccess: (message) => {
      // Show it at once; the invalidation then confirms it with the server's list.
      queryClient.setQueryData<SessionMessage[]>(sessionMessagesOf(sessionId), (current) =>
        upsert(current, message),
      );
      void queryClient.invalidateQueries({ queryKey: sessionMessagesOf(sessionId) });
    },
  });
}

export function useCancelSessionMessage(sessionId: string, onCancelled?: () => void) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (messageId: string) => api.cancelSessionMessage(sessionId, messageId),
    onSuccess: (message) => {
      queryClient.setQueryData<SessionMessage[]>(sessionMessagesOf(sessionId), (current) =>
        upsert(current, message),
      );
      // Here and not in `mutate`'s own callback: the row's Cancel button is
      // gone once the cache says "cancelled", and a callback on an unmounted
      // component never runs.
      onCancelled?.();
    },
    // Also on failure: a refused cancel usually means the reply was delivered
    // or expired meanwhile, and the list should say so.
    onSettled: () => queryClient.invalidateQueries({ queryKey: sessionMessagesOf(sessionId) }),
  });
}

/**
 * When a reply reaches the session, in words. The session's status only
 * changes the wording: sending is never blocked on it.
 */
export function deliveryHint(status: SessionStatus | undefined): string {
  switch (status) {
    case "waiting":
      return (
        "This session is waiting for permission. A reply cannot answer a permission prompt: " +
        "answer it in the session's terminal. The reply arrives at the end of the session's " +
        "current turn or with its next prompt."
      );
    case "idle":
    case "done":
      return (
        "This session is not working now, so the reply waits until the next time it reports " +
        "(a new prompt in its terminal, or the session being resumed)."
      );
    default:
      return (
        "The reply arrives at the end of the session's current turn, which then continues with " +
        "it, or with its next prompt."
      );
  }
}

/** True when a reply in this much text is worth a "Show more" toggle. */
export function isLongReply(text: string): boolean {
  return text.length > 240 || text.split("\n").length > 4;
}
