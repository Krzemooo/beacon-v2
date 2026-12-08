import { useMutation } from "@tanstack/react-query";
import { useId, useState } from "react";
import { Link } from "react-router";
import { kbApi, type MemoryKind } from "../../../api/kb";
import { ago } from "../../../sessions";
import { KIND_LABELS, MEMORY_KINDS } from "./memory";

// The server's bound for a query (MAX_QUERY in backend/src/beacon/api/knowledge.py).
const MAX_QUERY = 500;

// The search's `mode` in words; an unknown one is shown as the server sent it.
const MODES: Record<string, string> = {
  hybrid: "Hybrid: by meaning and by words",
  text_only: "Full text only: by words",
};

/** What the chat's search_history finds in the project for a query. Nothing is stored. */
export function MemorySearchCard({ slug }: { slug: string }) {
  const titleId = useId();
  const [q, setQ] = useState("");
  const [picked, setPicked] = useState<MemoryKind[]>([]);
  const search = useMutation({
    mutationFn: () =>
      kbApi.searchMemory(
        slug,
        q.trim(),
        // In the filter's order, so the same ticks send the same request.
        picked.length > 0 ? MEMORY_KINDS.filter((kind) => picked.includes(kind)) : null,
      ),
  });
  const result = search.data;

  return (
    <form
      className="card"
      aria-labelledby={titleId}
      onSubmit={(event) => {
        event.preventDefault();
        search.mutate();
      }}
    >
      <div className="card-header">
        <h2 className="card-title" id={titleId}>
          Search like the chat
        </h2>
      </div>
      <p className="hint">
        What the chat&apos;s memory search finds in this project for a question. Nothing is stored.
      </p>
      {/* Stacked, not a two-column grid: next to the tall kind list the query field was stretched
          and its label drifted away from it. */}
      <label>
        Query
        <input value={q} maxLength={MAX_QUERY} onChange={(e) => setQ(e.target.value)} />
      </label>
      <fieldset>
        <legend>Only these kinds (none ticked: all)</legend>
        <div className="row-form">
          {MEMORY_KINDS.map((kind) => (
            <label key={kind}>
              <input
                type="checkbox"
                checked={picked.includes(kind)}
                onChange={(e) =>
                  setPicked(e.target.checked ? [...picked, kind] : picked.filter((k) => k !== kind))
                }
              />
              {KIND_LABELS[kind]}
            </label>
          ))}
        </div>
      </fieldset>
      <button type="submit" disabled={q.trim() === "" || search.isPending}>
        {search.isPending ? "Searching…" : "Search"}
      </button>
      {search.error && <p role="alert">{search.error.message}</p>}
      {result && (
        <>
          <p className="hint">
            {MODES[result.mode] ?? result.mode}
            {result.note && `. ${result.note}`}
          </p>
          <h3 className="kicker">Hits ({result.hits.length})</h3>
          {result.hits.length === 0 ? (
            <p className="empty">
              Nothing found: no kept chunk matches, or every match is one search skips.
            </p>
          ) : (
            <ol className="chunks">
              {result.hits.map((hit) => (
                <li key={hit.id}>
                  <span className="meta">
                    {hit.score.toFixed(3)} · {KIND_LABELS[hit.kind]} ·{" "}
                    <time dateTime={hit.source_at}>{ago(hit.source_at)} ago</time>
                    {hit.session_id && (
                      <>
                        {" · "}
                        <Link to={`/sessions/${encodeURIComponent(hit.session_id)}`}>session</Link>
                      </>
                    )}
                  </span>
                  <pre className="text mono">{hit.content}</pre>
                  {hit.truncated && <p className="hint">Cut short here.</p>}
                </li>
              ))}
            </ol>
          )}
        </>
      )}
    </form>
  );
}
