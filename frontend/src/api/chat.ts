import { request } from "./client";
import type { components } from "./schema";
import { postSse } from "./sse";

// Types generated from the backend's OpenAPI schema (`npm run api:types`).
export type AiStatus = components["schemas"]["AiStatus"];
export type Conversation = components["schemas"]["ConversationOut"];
export type ConversationDetail = components["schemas"]["ConversationDetail"];
export type ChatMessage = components["schemas"]["MessageOut"];
export type Proposal = components["schemas"]["ProposalOut"];
export type ActionPolicy = components["schemas"]["ActionPolicyOut"];
export type Policy = ActionPolicy["policy"];

/** The events of one chat turn (`POST .../messages`), as the server sends them. */
export type TurnEvent =
  | {
      event: "status";
      data: {
        state: "thinking" | "loading_model" | "offline" | "unconfigured";
        detail: string | null;
      };
    }
  | { event: "delta"; data: { text: string } }
  | { event: "tool_call"; data: { id: string; name: string; args_preview: string } }
  | { event: "tool_result"; data: { id: string; name: string; ok: boolean; preview: string } }
  | { event: "proposal"; data: Proposal }
  | {
      event: "done";
      data: { message_id: string; model: string; usage: Record<string, number | null> };
    }
  | { event: "error"; data: { kind: "ai_failed" | "budget" | "loop_limit"; detail: string } };

const base = "/api/chat/conversations";
const one = (id: string) => `${base}/${encodeURIComponent(id)}`;

export const chatApi = {
  status: () => request<AiStatus>("/api/ai/status"),
  conversations: () => request<Conversation[]>(base),
  conversation: (id: string) => request<ConversationDetail>(one(id)),
  create: (body: { title?: string; model?: string | null } = {}) =>
    request<Conversation>(base, { method: "POST", body: JSON.stringify(body) }),
  // Only the fields present change; `model: null` goes back to the default.
  update: (id: string, body: { title?: string; model?: string | null }) =>
    request<Conversation>(one(id), { method: "PATCH", body: JSON.stringify(body) }),
  archive: (id: string) => request<void>(one(id), { method: "DELETE" }),
  /** Send a message; the turn's events arrive as they happen. */
  send: (id: string, content: string, signal?: AbortSignal) =>
    postSse(`${one(id)}/messages`, { content }, signal) as AsyncGenerator<TurnEvent>,
  /** Run a pending proposal as the operator (409 once it is no longer pending). */
  approve: (proposalId: string) =>
    request<Proposal>(`/api/proposals/${encodeURIComponent(proposalId)}/approve`, {
      method: "POST",
    }),
  reject: (proposalId: string) =>
    request<Proposal>(`/api/proposals/${encodeURIComponent(proposalId)}/reject`, {
      method: "POST",
    }),
  policies: () => request<ActionPolicy[]>("/api/settings/action-policies"),
  setPolicy: (action: string, policy: Policy) =>
    request<ActionPolicy>(`/api/settings/action-policies/${encodeURIComponent(action)}`, {
      method: "PUT",
      body: JSON.stringify({ policy }),
    }),
};
