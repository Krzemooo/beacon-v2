import { useQuery } from "@tanstack/react-query";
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
