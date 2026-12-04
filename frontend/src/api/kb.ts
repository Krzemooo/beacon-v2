import { request } from "./client";
import type { components } from "./schema";

// Types generated from the backend's OpenAPI schema (`npm run api:types`).
export type KbStatus = components["schemas"]["KbStatus"];
export type PathCheck = components["schemas"]["PathCheckOut"];
export type ProjectKb = components["schemas"]["ProjectKb"];
export type KbPage = components["schemas"]["KbPageOut"];
export type KbWrite = components["schemas"]["KbWriteOut"];
export type AdrRequest = components["schemas"]["AdrRequestOut"];
export type AdrPreview = components["schemas"]["AdrPreview"];
export type KnowledgeOverview = components["schemas"]["KnowledgeOverview"];
export type SharedPage = components["schemas"]["SharedPageOut"];
export type SharedPageText = components["schemas"]["PageOut"];
export type PromptPreview = components["schemas"]["PreviewOut"];
export type ResolveAction = components["schemas"]["ResolveIn"]["action"];

export const kbApi = {
  status: () => request<KbStatus>("/api/kb/status"),
  // `slug`: the project being edited, so its own current path is no overlap.
  validate: (path: string, slug?: string) => {
    const query = new URLSearchParams({ path });
    if (slug) query.set("project", slug);
    return request<PathCheck>(`/api/kb/validate?${query}`);
  },
  project: (slug: string) => request<ProjectKb>(`/api/projects/${encodeURIComponent(slug)}/kb`),
  knowledge: (slug: string) =>
    request<KnowledgeOverview>(`/api/projects/${encodeURIComponent(slug)}/knowledge`),
  knowledgePage: (slug: string, path: string) =>
    request<SharedPageText>(
      `/api/projects/${encodeURIComponent(slug)}/knowledge/page?${new URLSearchParams({ path })}`,
    ),
  // A read, sent as POST so the brief stays out of the URL (and the access log).
  previewPrompt: (slug: string, title: string, brief: string) =>
    request<PromptPreview>(`/api/projects/${encodeURIComponent(slug)}/knowledge/preview`, {
      method: "POST",
      body: JSON.stringify({ title, brief }),
    }),
  adrPreview: (slug: string, seq: number) =>
    request<AdrPreview>(`/api/projects/${encodeURIComponent(slug)}/decisions/${seq}/adr-preview`),
  resolve: (writeId: number, action: ResolveAction) =>
    request<KbWrite>(`/api/kb/writes/${writeId}/resolve`, {
      method: "POST",
      body: JSON.stringify({ action }),
    }),
  retry: (requestId: number) =>
    request<AdrRequest>(`/api/kb/adr-requests/${requestId}/retry`, { method: "POST" }),
};

/**
 * A link into the KB's web UI for a page, when its address is configured
 * (BEACON_KB_BROWSE_URL); otherwise null and the panel shows the path.
 * Each path segment is encoded on its own so the slashes stay slashes.
 */
export function kbLink(browseUrl: string | null, path: string): string | null {
  if (!browseUrl) return null;
  const encoded = path.split("/").map(encodeURIComponent).join("/");
  return `${browseUrl.replace(/\/+$/, "")}/${encoded}`;
}
