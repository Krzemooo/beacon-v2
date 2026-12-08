import { useId, useState } from "react";
import { Link } from "react-router";
import type { MemoryChunk, MemoryExclusion, MemoryKind } from "../../../api/kb";
import { useMemory, useMemoryChunk } from "../../../kb";
import { ago } from "../../../sessions";
import { EXCLUSIONS, KIND_LABELS, MEMORY_KINDS, sourceLink } from "./memory";

/** The project's chunks, newest first: what the chat's search reads, and why it would skip one. */
export function MemoryCard({ slug }: { slug: string }) {
  const titleId = useId();
  const [kind, setKind] = useState<MemoryKind | null>(null);
  // One chunk open at a time: its text is fetched when it is opened.
  const [open, setOpen] = useState<number | null>(null);
  const query = useMemory(slug, kind);
  const chunks = query.data?.pages.flatMap((page) => page.chunks) ?? [];

  return (
    <section className="card overview-wide" aria-labelledby={titleId}>
      <div className="card-header">
        <h2 className="card-title" id={titleId}>
          Memory
        </h2>
        {chunks.length > 0 && <span className="kicker">Newest first · {chunks.length} loaded</span>}
      </div>
      <p className="hint">
        The chunks the chat&apos;s search reads. A chunk with a red badge is kept but skipped by
        search; hover the badge for the reason.
      </p>
      <div className="row-form">
        <label>
          Kind
          <select
            value={kind ?? ""}
            onChange={(e) => {
              const picked = MEMORY_KINDS.find((k) => k === e.target.value);
              setKind(picked ?? null);
            }}
          >
            <option value="">All kinds</option>
            {MEMORY_KINDS.map((k) => (
              <option key={k} value={k}>
                {KIND_LABELS[k]}
              </option>
            ))}
          </select>
        </label>
      </div>
      {query.error && !query.isFetchNextPageError && <p role="alert">{query.error.message}</p>}
      {query.isPending ? (
        <p className="empty">Loading…</p>
      ) : chunks.length === 0 ? (
        query.error ? null : (
          <p className="empty">
            {kind
              ? `No ${KIND_LABELS[kind].toLowerCase()} chunk is kept for this project.`
              : "Nothing is kept yet: chunks are cut as sessions run, tasks finish and entries are written."}
          </p>
        )
      ) : (
        <div className="table-wrap">
          <table className="stack">
            <thead>
              <tr>
                <th>Chunk</th>
                <th>Kind</th>
                <th>Visibility</th>
                <th>Embedding</th>
                <th>Search</th>
                <th>From</th>
              </tr>
            </thead>
            <tbody>
              {chunks.map((chunk) => (
                <ChunkRows
                  key={chunk.id}
                  slug={slug}
                  chunk={chunk}
                  open={open === chunk.id}
                  onToggle={() => setOpen(open === chunk.id ? null : chunk.id)}
                />
              ))}
            </tbody>
          </table>
        </div>
      )}
      {query.hasNextPage && (
        <div className="card-footer">
          <button
            type="button"
            disabled={query.isFetchingNextPage}
            onClick={() => query.fetchNextPage()}
          >
            {query.isFetchingNextPage ? "Loading…" : "Load more"}
          </button>
          {query.isFetchNextPageError && <p role="alert">{query.error?.message}</p>}
        </div>
      )}
    </section>
  );
}

function ChunkRows({
  slug,
  chunk,
  open,
  onToggle,
}: {
  slug: string;
  chunk: MemoryChunk;
  open: boolean;
  onToggle: () => void;
}) {
  return (
    <>
      <tr>
        <td className="head">
          <button type="button" className="llm-toggle" aria-expanded={open} onClick={onToggle}>
            Chunk {chunk.id}
          </button>
          <pre className="text meta">{chunk.preview}</pre>
        </td>
        <td className="inline">{KIND_LABELS[chunk.kind]}</td>
        <td className="inline" data-label="Visibility">
          {chunk.visibility ? <span className="chip">{chunk.visibility}</span> : "—"}
        </td>
        <td className="inline" data-label="Embedding">
          {chunk.embedded ? "embedded" : "waiting for the worker"}
        </td>
        <td className="inline" data-label="Search">
          <Exclusions reasons={chunk.excluded} />
        </td>
        <td className="inline" data-label="From">
          <time dateTime={chunk.source_at}>{ago(chunk.source_at)} ago</time>
        </td>
      </tr>
      {open && (
        <tr>
          <td className="full" colSpan={6}>
            <ChunkText slug={slug} id={chunk.id} />
          </td>
        </tr>
      )}
    </>
  );
}

function Exclusions({ reasons }: { reasons: MemoryExclusion[] }) {
  if (reasons.length === 0) return <>found by search</>;
  return (
    <>
      {reasons.map((reason) => (
        <span key={reason} className="chip chip-quarantined" title={EXCLUSIONS[reason].why}>
          {EXCLUSIONS[reason].label}
        </span>
      ))}
    </>
  );
}

function ChunkText({ slug, id }: { slug: string; id: number }) {
  const query = useMemoryChunk(slug, id);
  if (query.error) return <p role="alert">{query.error.message}</p>;
  if (!query.data) return <p className="empty">Loading…</p>;
  const { content, truncated, source, excluded } = query.data;
  const link = source ? sourceLink(slug, source) : null;
  return (
    <>
      {source && link && (
        <p>
          <Link to={link.to}>{link.label}</Link>
          {source.kind === "kb_page" && <span className="meta mono"> {source.ref}</span>}
        </p>
      )}
      {excluded.length > 0 && (
        <ul className="hint">
          {excluded.map((reason) => (
            <li key={reason}>{EXCLUSIONS[reason].why}</li>
          ))}
        </ul>
      )}
      <pre className="text mono digest" aria-label={`Text of chunk ${id}`}>
        {content}
      </pre>
      {truncated && <p className="hint">The text is cut short here; the source has the rest.</p>}
    </>
  );
}
