import { type MachineAudience, request, requestText } from "./client";
import type { components } from "./schema";

// Types generated from the backend's OpenAPI schema (`npm run api:types`).
export type LedgerEntry = components["schemas"]["EntryOut"];
export type LedgerEntryIn = components["schemas"]["EntryIn"];
export type LedgerType = LedgerEntry["type"];
export type CurrentItem = components["schemas"]["CurrentOut"];
export type ReviewItem = components["schemas"]["ReviewItemOut"];
export type Quarantine = components["schemas"]["QuarantineOut"];
export type QuarantineIn = components["schemas"]["QuarantineIn"];
export type LedgerHealth = components["schemas"]["LedgerHealth"];
export type Audience = MachineAudience;

/**
 * What the panel's form writes. Checkpoints and retractions are the server's;
 * an answer needs the question's id, which agents give through the API.
 */
export const WRITABLE_TYPES: LedgerEntryIn["type"][] = [
  "finding",
  "decision",
  "convention",
  "question",
  "status",
  "handoff",
];
export const DECIDABLE: ReadonlySet<string> = new Set(["decision", "convention"]);

const project = (slug: string) => `/api/projects/${encodeURIComponent(slug)}/ledger`;
const entry = (slug: string, id: string) => `${project(slug)}/entries/${encodeURIComponent(id)}`;

export type TailParams = { types?: string; limit?: number };

export const ledgerApi = {
  // Newest first: the panel shows the latest entries at the top.
  entries: (slug: string, { types, limit = 100 }: TailParams = {}) => {
    const query = new URLSearchParams({ order: "desc", limit: String(limit) });
    if (types) query.set("types", types);
    return request<LedgerEntry[]>(`${project(slug)}/entries?${query}`);
  },
  search: (slug: string, q: string) =>
    request<LedgerEntry[]>(`${project(slug)}/search?${new URLSearchParams({ q })}`),
  current: (slug: string) => request<CurrentItem[]>(`${project(slug)}/current`),
  // The digest an agent of `audience` would get; the panel's preview moves no cursor.
  digest: (slug: string, audience: Audience, budget: number) =>
    requestText(
      `${project(slug)}/digest?${new URLSearchParams({ audience, budget_chars: String(budget) })}`,
    ),
  append: (slug: string, body: LedgerEntryIn) =>
    request<LedgerEntry>(`${project(slug)}/entries`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  accept: (slug: string, id: string, reason?: string) =>
    request<LedgerEntry>(`${entry(slug, id)}/accept`, {
      method: "POST",
      body: JSON.stringify({ reason: reason || null }),
    }),
  reject: (slug: string, id: string, reason?: string) =>
    request<LedgerEntry>(`${entry(slug, id)}/reject`, {
      method: "POST",
      body: JSON.stringify({ reason: reason || null }),
    }),
  retract: (slug: string, id: string, reason: string) =>
    request<LedgerEntry>(`${entry(slug, id)}/retract`, {
      method: "POST",
      body: JSON.stringify({ reason }),
    }),
  review: () => request<ReviewItem[]>("/api/ledger/review"),
  health: () => request<LedgerHealth>("/api/ledger/health"),
  quarantines: () => request<Quarantine[]>("/api/ledger/quarantine"),
  quarantine: (body: QuarantineIn) =>
    request<Quarantine>("/api/ledger/quarantine", { method: "POST", body: JSON.stringify(body) }),
  lift: (quarantineId: string) =>
    request<Quarantine>(`/api/ledger/quarantine/${encodeURIComponent(quarantineId)}`, {
      method: "DELETE",
    }),
};

const ULID_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ";

/**
 * A new ULID: 10 characters of milliseconds, 16 random. The client picks an
 * entry's id so a retried request is stored once.
 */
export function newUlid(now: number = Date.now()): string {
  let time = "";
  for (let i = 0, t = now; i < 10; i++, t = Math.floor(t / 32)) {
    time = ULID_ALPHABET[t % 32] + time;
  }
  const random = crypto.getRandomValues(new Uint8Array(16));
  return time + Array.from(random, (byte) => ULID_ALPHABET[byte % 32]).join("");
}
