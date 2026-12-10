import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  type Audience,
  DECIDABLE,
  type LedgerEntry,
  type TailParams,
  ledgerApi,
} from "./api/ledger";

// Everything under ["ledger"]: a `ledger` frame from the stream (ids only)
// invalidates the lot and whatever is on screen is re-read.
export const ledgerKey = ["ledger"] as const;
export const ledgerEntriesKey = (slug: string, params: TailParams) =>
  ["ledger", slug, "entries", params] as const;
export const ledgerSearchKey = (slug: string, q: string) => ["ledger", slug, "search", q] as const;
export const ledgerCurrentKey = (slug: string) => ["ledger", slug, "current"] as const;
export const ledgerDigestKey = (slug: string, audience: Audience, budget: number) =>
  ["ledger", slug, "digest", audience, budget] as const;
export const reviewKey = ["ledger", "review"] as const;
export const ledgerHealthKey = ["ledger", "health"] as const;
export const quarantinesKey = ["ledger", "quarantine"] as const;

export function useLedgerEntries(slug: string, params: TailParams) {
  return useQuery({
    queryKey: ledgerEntriesKey(slug, params),
    queryFn: () => ledgerApi.entries(slug, params),
  });
}

export function useLedgerSearch(slug: string, q: string) {
  return useQuery({
    queryKey: ledgerSearchKey(slug, q),
    queryFn: () => ledgerApi.search(slug, q),
    enabled: q.length > 0,
  });
}

export function useLedgerCurrent(slug: string) {
  return useQuery({ queryKey: ledgerCurrentKey(slug), queryFn: () => ledgerApi.current(slug) });
}

export function useDigestPreview(slug: string, audience: Audience, budget: number) {
  return useQuery({
    queryKey: ledgerDigestKey(slug, audience, budget),
    queryFn: () => ledgerApi.digest(slug, audience, budget),
  });
}

export function useReviewQueue() {
  return useQuery({ queryKey: reviewKey, queryFn: ledgerApi.review });
}

export function useLedgerHealth() {
  // Rows stranded in the default partition appear with nothing on the
  // stream to announce them going away again, so this is also polled.
  return useQuery({ queryKey: ledgerHealthKey, queryFn: ledgerApi.health, refetchInterval: 60_000 });
}

export function useQuarantines() {
  return useQuery({ queryKey: quarantinesKey, queryFn: ledgerApi.quarantines });
}

/** After any ledger write from the panel: every ledger query and the audit log. */
export function useRefreshLedger() {
  const queryClient = useQueryClient();
  return () =>
    Promise.all([
      queryClient.invalidateQueries({ queryKey: ledgerKey }),
      queryClient.invalidateQueries({ queryKey: ["audit"] }),
    ]);
}

/**
 * The verdict on each decided proposal, by the proposal's id. Accepting or
 * rejecting appends a copy of the proposal with the new status (the ledger is
 * append-only), and that copy names the proposal in `derived_from`. Only
 * verdicts among `entries` are found.
 */
export function verdictsByProposal(entries: LedgerEntry[]): Map<string, LedgerEntry> {
  const verdicts = new Map<string, LedgerEntry>();
  for (const entry of entries) {
    if (!DECIDABLE.has(entry.type)) continue;
    if (entry.status !== "accepted" && entry.status !== "rejected") continue;
    for (const id of entry.derived_from) verdicts.set(id, entry);
  }
  return verdicts;
}

/** Who wrote it, as the panel shows it: "human", or "agent on mac-mini (codex)". */
export function authorLabel(entry: LedgerEntry): string {
  const p = entry.provenance;
  if (p.actor_kind === "human") return "human";
  if (p.actor_kind === "system") return "Beacon";
  const where = p.machine ? ` on ${p.machine}` : "";
  return `${p.agent ?? "agent"}${where}`;
}

/** The text parts of a body, joined: the only parts the panel renders. */
export function bodyText(entry: Pick<LedgerEntry, "body">): string {
  return entry.body
    .filter((part) => part.kind === "text" && typeof part.text === "string")
    .map((part) => part.text as string)
    .join("\n\n");
}

/** The live quarantine on this source, if any. */
export function liveQuarantine<T extends { source_kind: string; source_id: string; lifted_at: string | null }>(
  quarantines: T[] | undefined,
  kind: "machine" | "session",
  id: string,
): T | undefined {
  return quarantines?.find((q) => q.source_kind === kind && q.source_id === id && !q.lifted_at);
}
