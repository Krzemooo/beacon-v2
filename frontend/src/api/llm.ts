import { request } from "./client";
import type { components } from "./schema";

// Types generated from the backend's OpenAPI schema (`npm run api:types`).
export type LlmStatus = components["schemas"]["LlmStatus"];
export type LlmCall = components["schemas"]["LlmCall"];
export type LlmCallDetail = components["schemas"]["LlmCallDetail"];
export type LlmCallPage = components["schemas"]["LlmCallPage"];
export type LlmMessage = components["schemas"]["LlmMessage"];
export type LlmCallStatus = LlmCall["status"];

/** Calls per page; "Load older" asks for the next one. */
export const LLM_PAGE = 25;

export const llmApi = {
  status: () => request<LlmStatus>("/api/llm/status"),
  // `cursor` is the opaque `next_cursor` of the previous page (absent: the newest calls).
  calls: (cursor?: string) => {
    const query = new URLSearchParams({ limit: String(LLM_PAGE) });
    if (cursor) query.set("cursor", cursor);
    return request<LlmCallPage>(`/api/llm/calls?${query}`);
  },
  call: (spanId: string) => request<LlmCallDetail>(`/api/llm/calls/${encodeURIComponent(spanId)}`),
};
