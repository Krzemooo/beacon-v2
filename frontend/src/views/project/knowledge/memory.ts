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

/**
 * A chunk's text split at its first line. Beacon writes that line when it cuts
 * the chunk ("<project> > session <id>", "<project> > task (done): <title>",
 * retrieval/chunk.py): it says where the chunk came from, so the list shows it
 * as the title, without the project, which the tab already names.
 */
export function splitChunk(text: string, slug: string): { title: string; body: string } {
  const cut = text.indexOf("\n");
  const head = cut === -1 ? text : text.slice(0, cut);
  const body = cut === -1 ? "" : text.slice(cut + 1);
  const prefix = `${slug} > `;
  return {
    title: head.startsWith(prefix) ? head.slice(prefix.length) : head,
    body,
  };
}

/**
 * Pages grouped by the folder they sit in, in the order they come. A folder
 * is named relative to the folder every page shares (that is the project's
 * own KB folder), or by its last segment when all pages sit in one.
 */
export function pageGroups<T extends { path: string }>(
  pages: readonly T[],
): { folder: string; pages: T[] }[] {
  // Each page's folder, as segments ("a/b/page" -> ["a", "b"]).
  const parents = pages.map((page) =>
    page.path.slice(0, Math.max(page.path.lastIndexOf("/"), 0)).split("/"),
  );
  // The longest run of leading segments every parent has.
  let common = 0;
  while (
    parents.length > 0 &&
    common < parents[0].length &&
    parents.every((parts) => parts[common] === parents[0][common])
  ) {
    common += 1;
  }
  const groups = new Map<string, T[]>();
  pages.forEach((page, index) => {
    const parts = parents[index];
    const folder = parts.slice(common).join("/") || parts.slice(0, common).at(-1) || "/";
    const group = groups.get(folder);
    if (group) group.push(page);
    else groups.set(folder, [page]);
  });
  return [...groups].map(([folder, grouped]) => ({ folder, pages: grouped }));
}
