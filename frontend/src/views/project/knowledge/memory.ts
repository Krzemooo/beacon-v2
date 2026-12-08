import type { MemoryExclusion, MemoryKind, MemorySource } from "../../../api/kb";

// The kinds in the order the filter and the search offer them.
export const MEMORY_KINDS: readonly MemoryKind[] = [
  "transcript_window",
  "task_result",
  "chat_summary",
  "ledger_entry",
  "kb_page",
];

export const KIND_LABELS: Record<MemoryKind, string> = {
  transcript_window: "Transcript window",
  task_result: "Task result",
  chat_summary: "Chat summary",
  ledger_entry: "Ledger entry",
  kb_page: "KB page",
};

// Why search skips a chunk: a short word for the badge, a sentence for its tooltip.
export const EXCLUSIONS: Record<MemoryExclusion, { label: string; why: string }> = {
  retracted: {
    label: "retracted",
    why: "The ledger entry was retracted, so search skips it.",
  },
  quarantined: {
    label: "quarantined",
    why: "The machine or session that wrote the entry is quarantined, so search skips it until the quarantine is lifted.",
  },
  audience: {
    label: "hidden from chat",
    why: "Its visibility is above what the chat's audience may read (BEACON_AI_LEDGER_AUDIENCE), so the chat's search skips it.",
  },
  not_shared: {
    label: "not shared",
    why: "The KB page is no longer shared (or was removed), so search skips it.",
  },
};

/** Where the panel shows what a chunk was cut from. */
export function sourceLink(slug: string, source: MemorySource): { to: string; label: string } {
  const project = `/projects/${encodeURIComponent(slug)}`;
  switch (source.kind) {
    case "session":
      return {
        to: `/sessions/${encodeURIComponent(source.ref)}`,
        label: "Open the session",
      };
    case "task":
      return {
        to: `/tasks/${encodeURIComponent(source.ref)}`,
        label: "Open the task",
      };
    // The ledger and the KB have no page per entry: their tabs list them.
    case "ledger":
      return { to: `${project}?tab=ledger`, label: "Open the ledger" };
    case "kb_page":
      return { to: `${project}?tab=kb`, label: "Open the KB tab" };
  }
}

/** "2 open · 3 done" from a count per key; zeros left out. */
export function countsLine(counts: Record<string, number>): string {
  return Object.entries(counts)
    .filter(([, count]) => count > 0)
    .map(([key, count]) => `${count} ${key}`)
    .join(" · ");
}
