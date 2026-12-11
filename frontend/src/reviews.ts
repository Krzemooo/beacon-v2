import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, type CommentSide, type ReviewComment, type ReviewFile } from "./api/client";
import { taskKey } from "./tasks";

// The review page sits under the task's key, so a `task` frame from the stream
// (which invalidates ["tasks"]) also re-reads the page.
export const reviewKey = (taskId: string) => [...taskKey(taskId), "review"] as const;

const ACTIVE_REFRESH_MS = 3_000;

export function useReview(taskId: string) {
  return useQuery({
    queryKey: reviewKey(taskId),
    queryFn: () => api.review(taskId),
    // A model run and a submit finish in the worker with nothing on the stream
    // for this page, so it is re-read while one is under way.
    refetchInterval: (query) => {
      const page = query.state.data;
      const busy =
        page?.runs.some((r) => r.status === "queued" || r.status === "running") ||
        page?.reviews.some((r) => r.state === "pending");
      return busy ? ACTIVE_REFRESH_MS : false;
    },
  });
}

/** After any review write: the page itself (drafts, reviews and runs come with it) and the audit log. */
export function useRefreshReview(taskId: string) {
  const queryClient = useQueryClient();
  return () =>
    Promise.all([
      queryClient.invalidateQueries({ queryKey: reviewKey(taskId) }),
      queryClient.invalidateQueries({ queryKey: ["audit"] }),
    ]);
}

export type DiffLine = {
  kind: "hunk" | "add" | "del" | "context" | "note";
  /** The line as GitHub sent it, without its leading +, - or space for code lines. */
  text: string;
  /** Number on the base side (deleted and unchanged lines). */
  oldNo: number | null;
  /** Number on the head side (added and unchanged lines). */
  newNo: number | null;
};

const HUNK = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/;

/**
 * A file's unified-diff `patch` as lines with their old and new numbers,
 * counted from each hunk header. Lines are classified by their first
 * character; nothing is interpreted as markup.
 */
export function parsePatch(patch: string): DiffLine[] {
  const lines: DiffLine[] = [];
  let oldNo = 0;
  let newNo = 0;
  for (const raw of patch.split("\n")) {
    const hunk = HUNK.exec(raw);
    if (hunk) {
      oldNo = Number(hunk[1]);
      newNo = Number(hunk[2]);
      lines.push({ kind: "hunk", text: raw, oldNo: null, newNo: null });
    } else if (raw.startsWith("+")) {
      lines.push({ kind: "add", text: raw.slice(1), oldNo: null, newNo: newNo++ });
    } else if (raw.startsWith("-")) {
      lines.push({ kind: "del", text: raw.slice(1), oldNo: oldNo++, newNo: null });
    } else if (raw.startsWith(" ")) {
      lines.push({ kind: "context", text: raw.slice(1), oldNo: oldNo++, newNo: newNo++ });
    } else if (raw.startsWith("\\")) {
      // "\ No newline at end of file": belongs to the line above, has no number.
      lines.push({ kind: "note", text: raw, oldNo: null, newNo: null });
    }
    // Anything else (the empty tail after the last newline) is not a diff line.
  }
  return lines;
}

/**
 * The side a comment on this line goes to, or null when GitHub would refuse
 * one. A deleted line is LEFT and an added one RIGHT; an unchanged line is on
 * both, so RIGHT is preferred.
 */
export function commentSide(line: DiffLine, file: ReviewFile): { side: CommentSide; no: number } | null {
  const right = new Set(file.commentable.RIGHT);
  const left = new Set(file.commentable.LEFT);
  if (line.kind === "add" && line.newNo !== null && right.has(line.newNo)) {
    return { side: "RIGHT", no: line.newNo };
  }
  if (line.kind === "del" && line.oldNo !== null && left.has(line.oldNo)) {
    return { side: "LEFT", no: line.oldNo };
  }
  if (line.kind === "context") {
    if (line.newNo !== null && right.has(line.newNo)) return { side: "RIGHT", no: line.newNo };
    if (line.oldNo !== null && left.has(line.oldNo)) return { side: "LEFT", no: line.oldNo };
  }
  return null;
}

/** The key a line is looked up by in `commentsByLine`, e.g. "RIGHT:12". */
export const lineKey = (side: CommentSide, line: number) => `${side}:${line}`;

/**
 * Comments that belong under a line of today's diff, grouped by line: not a
 * discarded draft (gone) and not an outdated one (made on an older commit, its
 * line may hold other code now; the page lists those apart).
 */
export function commentsByLine(comments: ReviewComment[], path: string): Map<string, ReviewComment[]> {
  const grouped = new Map<string, ReviewComment[]>();
  for (const comment of comments) {
    if (comment.path !== path || comment.state === "discarded") continue;
    if (comment.state === "draft" && comment.outdated) continue;
    const key = lineKey(comment.side, comment.line);
    grouped.set(key, [...(grouped.get(key) ?? []), comment]);
  }
  return grouped;
}

/** Drafts that the next submit will send: not discarded, not on an older head commit. */
export function currentDrafts(comments: ReviewComment[]): ReviewComment[] {
  return comments.filter((c) => c.state === "draft" && !c.outdated);
}

export type DraftCount = { model: number; mine: number };

/** How many current drafts each file has, by who wrote them. */
export function draftCounts(comments: ReviewComment[]): Map<string, DraftCount> {
  const counts = new Map<string, DraftCount>();
  for (const draft of currentDrafts(comments)) {
    const count = counts.get(draft.path) ?? { model: 0, mine: 0 };
    if (draft.author_kind === "reviewer_model") count.model += 1;
    else count.mine += 1;
    counts.set(draft.path, count);
  }
  return counts;
}

/** "src/app/main.py" as its folder ("src/app/") and its name ("main.py"). */
export function splitPath(path: string): { dir: string; name: string } {
  const cut = path.lastIndexOf("/") + 1;
  return { dir: path.slice(0, cut), name: path.slice(cut) };
}

/**
 * `url` when it is an http(s) link, else null. PR and review URLs come from
 * GitHub through the server; a `javascript:` value must never reach an href.
 */
export function safeHttpUrl(url: string | null | undefined): string | null {
  if (!url) return null;
  try {
    const parsed = new URL(url);
    return parsed.protocol === "https:" || parsed.protocol === "http:" ? parsed.href : null;
  } catch {
    return null;
  }
}
