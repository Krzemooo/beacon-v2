import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { chatApi } from "./api/chat";

// Everything under ["chat"]: a `chat` or `proposal` frame from the global
// stream ("this conversation changed") invalidates the lot.
export const chatKey = ["chat"] as const;
export const conversationsKey = ["chat", "conversations"] as const;
export const conversationKey = (id: string) => ["chat", "conversation", id] as const;
export const aiStatusKey = ["chat", "ai-status"] as const;
export const policiesKey = ["chat", "action-policies"] as const;

export function useAiStatus() {
  // The server caches reachability for 15 s; re-asking every 30 s keeps the
  // "offline" banner honest without a click.
  return useQuery({ queryKey: aiStatusKey, queryFn: chatApi.status, refetchInterval: 30_000 });
}

export function useActionPolicies() {
  return useQuery({ queryKey: policiesKey, queryFn: chatApi.policies });
}

export function useConversations() {
  return useQuery({ queryKey: conversationsKey, queryFn: chatApi.conversations });
}

export function useConversation(id: string | undefined) {
  return useQuery({
    queryKey: conversationKey(id ?? ""),
    queryFn: () => chatApi.conversation(id!),
    enabled: id !== undefined,
  });
}

/** Pick the model of a conversation; `null` goes back to the server's default. */
export function useSetConversationModel(id: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (model: string | null) => chatApi.update(id, { model }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: conversationKey(id) }),
  });
}

// --- Pure helpers (tested in chat.test.ts) -----------------------------------

// The panel's text is English; en-GB writes "27 Nov, 14:31" with a 24-hour
// clock, which is how the chat shows times.
const LOCALE = "en-GB";
const clock = new Intl.DateTimeFormat(LOCALE, { hour: "2-digit", minute: "2-digit" });
const dayMonth = new Intl.DateTimeFormat(LOCALE, { day: "numeric", month: "short" });
const dayMonthYear = new Intl.DateTimeFormat(LOCALE, {
  day: "numeric",
  month: "short",
  year: "numeric",
});
const weekday = new Intl.DateTimeFormat(LOCALE, { weekday: "short" });

function sameDay(a: Date, b: Date): boolean {
  return (
    a.getFullYear() === b.getFullYear() &&
    a.getMonth() === b.getMonth() &&
    a.getDate() === b.getDate()
  );
}

/** "14:31" today, "27 Nov, 14:31" another day, "27 Nov 2025, 14:31" another year. */
export function shortTime(iso: string, now: Date = new Date()): string {
  const at = new Date(iso);
  if (sameDay(at, now)) return clock.format(at);
  const day = at.getFullYear() === now.getFullYear() ? dayMonth : dayMonthYear;
  return `${day.format(at)}, ${clock.format(at)}`;
}

/**
 * How long ago a conversation last moved, for the list: "now", "5 min",
 * "14:31" (today), "yesterday", "Mon" (this week), "27 Nov", "27 Nov 2025".
 */
export function listAge(iso: string, now: Date = new Date()): string {
  const at = new Date(iso);
  const minutes = Math.floor((now.getTime() - at.getTime()) / 60_000);
  if (minutes < 1) return "now";
  if (minutes < 60) return `${minutes} min`;
  if (sameDay(at, now)) return clock.format(at);
  const yesterday = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1);
  if (sameDay(at, yesterday)) return "yesterday";
  if (minutes < 6 * 24 * 60) return weekday.format(at);
  return (at.getFullYear() === now.getFullYear() ? dayMonth : dayMonthYear).format(at);
}

/** "7c1e…d2": enough of an id to tell rows apart; the whole id goes in a title. */
export function shortId(id: string): string {
  return id.length > 10 ? `${id.slice(0, 4)}…${id.slice(-2)}` : id;
}

/**
 * The first line of a stored tool result that is data, for the collapsed
 * row: the untrusted-data note and the fence markers are skipped.
 */
export function toolPreview(text: string | null | undefined): string {
  const lines = (text ?? "").split("\n");
  const line =
    lines.find((l) => l.trim() && !l.startsWith("The block below") && !l.startsWith("<<<")) ??
    "";
  return line.length > 100 ? `${line.slice(0, 99)}…` : line;
}

/** A stored tool result is an error when the server wrote `{"error": ...}`. */
export function toolFailed(text: string | null | undefined): boolean {
  return (text ?? "").startsWith('{"error"');
}
