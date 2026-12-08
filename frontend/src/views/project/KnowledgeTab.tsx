import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import { kbApi, type SharedPage } from "../../api/kb";
import { useKnowledgePage, useProjectKnowledge } from "../../kb";
import { ago } from "../../sessions";
import { InventoryCard } from "./knowledge/InventoryCard";
import { MemoryCard } from "./knowledge/MemoryCard";
import { MemorySearchCard } from "./knowledge/MemorySearchCard";

// The server's bounds for a task (backend/src/beacon/board/service.py).
const MAX_TITLE = 200;
const MAX_BRIEF = 6000;

// Starting points for the preview: the small tasks that get delegated.
const EXAMPLES = [
  {
    label: "Unit tests",
    title: "Write unit tests for the importer",
    brief: "Cover the importer with pytest fixtures: the happy path and a malformed input.",
  },
  {
    label: "Refactor",
    title: "Refactor the retry helper",
    brief:
      "Split the retry helper into smaller functions. Keep the behaviour and the public names.",
  },
  {
    label: "Review",
    title: "Review this change",
    brief: "Review the diff for naming, error handling and tests against our conventions.",
  },
] as const;

/**
 * What Beacon keeps for the project: counts of everything, the retrieval
 * memory the chat searches (with a search to try), the shared KB pages (the
 * text a hosted model may be given), and the prompt a delegate would get for
 * a task, built by the same code that builds the real one.
 */
export function KnowledgeTab({ slug }: { slug: string }) {
  return (
    <div className="overview">
      <InventoryCard slug={slug} />
      <MemorySearchCard slug={slug} />
      {/* Full width: its rows carry a preview that is unreadable in half a row. */}
      <MemoryCard slug={slug} />
      <StoredPages slug={slug} />
      <PromptPreview slug={slug} />
    </div>
  );
}

function StoredPages({ slug }: { slug: string }) {
  const query = useProjectKnowledge(slug);
  // One page open at a time: its text is fetched when it is opened.
  const [open, setOpen] = useState<string | null>(null);
  const data = query.data;

  return (
    <div className="card">
      <div className="card-header">
        <h2 className="card-title">Shared pages</h2>
        {data && <span className="kicker">{data.shared_total} shared</span>}
      </div>
      <p className="hint">
        Pages of this project&apos;s KB whose front matter says <code>visibility: shared</code>.
        Beacon keeps their text and offers passages of it to delegates with their task. No other
        page&apos;s text is kept.
      </p>
      {query.error && <p role="alert">{query.error.message}</p>}
      {query.isPending && <p className="empty">Loading…</p>}
      {data && !data.embedding_enabled && (
        <p className="hint">
          Embeddings are off (<code>BEACON_AI_EMBED_MODEL</code>): nothing is offered to delegates
          until they are on.
        </p>
      )}
      {data && data.pages.length === 0 && (
        <p className="empty">
          No page is shared yet. Add <code>visibility: shared</code> to a page&apos;s front matter
          in the KB; the next poll picks it up.
        </p>
      )}
      {data && data.pages.length > 0 && (
        <div className="table-wrap">
          <table className="stack">
            <thead>
              <tr>
                <th>Page</th>
                <th>Kind</th>
                <th>Characters</th>
                <th>Chunks embedded</th>
                <th>Changed</th>
              </tr>
            </thead>
            <tbody>
              {data.pages.map((page) => (
                <PageRows
                  key={page.path}
                  slug={slug}
                  page={page}
                  open={open === page.path}
                  onToggle={() => setOpen(open === page.path ? null : page.path)}
                />
              ))}
            </tbody>
          </table>
        </div>
      )}
      {data && data.shared_total > data.pages.length && (
        <p className="hint">
          Showing {data.pages.length} of {data.shared_total}.
        </p>
      )}
      {data && (
        <p className="hint">
          {data.not_shared === 0
            ? "Every page of the project's KB is shared."
            : `${data.not_shared} other page${data.not_shared === 1 ? "" : "s"} of the project's KB, not kept.`}
        </p>
      )}
    </div>
  );
}

function PageRows({
  slug,
  page,
  open,
  onToggle,
}: {
  slug: string;
  page: SharedPage;
  open: boolean;
  onToggle: () => void;
}) {
  const waiting = page.chunks - page.embedded;
  return (
    <>
      <tr>
        <td className="head">
          <button type="button" className="llm-toggle" aria-expanded={open} onClick={onToggle}>
            {page.title ?? page.path}
          </button>
          <div className="meta mono">{page.path}</div>
        </td>
        <td className="inline">{page.status ? `${page.kind} · ${page.status}` : page.kind}</td>
        <td className="minor">{page.chars}</td>
        <td className="inline" data-label="Embedded">
          {page.embedded} of {page.chunks}
          {waiting > 0 && " (waiting for the worker)"}
        </td>
        <td className="inline" data-label="Changed">
          {page.shared_at ? <time dateTime={page.shared_at}>{ago(page.shared_at)} ago</time> : "—"}
        </td>
      </tr>
      {open && (
        <tr>
          <td className="full" colSpan={5}>
            <PageText slug={slug} path={page.path} />
          </td>
        </tr>
      )}
    </>
  );
}

function PageText({ slug, path }: { slug: string; path: string }) {
  const query = useKnowledgePage(slug, path);
  if (query.error) return <p role="alert">{query.error.message}</p>;
  if (!query.data) return <p className="empty">Loading…</p>;
  const { body, chunks } = query.data;
  return (
    <>
      <h3 className="kicker">Text kept</h3>
      <pre className="text mono digest" aria-label={`Text of ${path}`}>
        {body}
      </pre>
      <h3 className="kicker">
        {chunks.length} chunk{chunks.length === 1 ? "" : "s"}
      </h3>
      <ol className="chunks">
        {chunks.map((chunk, index) => (
          <li key={index}>
            <span className="meta">{chunk.embedded ? "embedded" : "not embedded yet"}</span>
            <pre className="text mono">{chunk.text}</pre>
          </li>
        ))}
      </ol>
    </>
  );
}

function PromptPreview({ slug }: { slug: string }) {
  const [title, setTitle] = useState("");
  const [brief, setBrief] = useState("");
  const build = useMutation({
    mutationFn: () => kbApi.previewPrompt(slug, title.trim(), brief.trim()),
  });
  const ready = title.trim() !== "" && brief.trim() !== "";
  const result = build.data;

  return (
    <form
      className="card"
      onSubmit={(event) => {
        event.preventDefault();
        build.mutate();
      }}
    >
      <div className="card-header">
        <h2 className="card-title">Example prompt</h2>
      </div>
      <p className="hint">
        What a delegate would be given for a task with this title and brief: the passages Beacon
        finds, inside the prompt as a session receives it. Nothing is assigned or stored.
      </p>
      <div className="row-form">
        <span className="meta">Start from</span>
        {EXAMPLES.map((example) => (
          <button
            key={example.label}
            type="button"
            onClick={() => {
              setTitle(example.title);
              setBrief(example.brief);
            }}
          >
            {example.label}
          </button>
        ))}
      </div>
      <div className="form-grid">
        <label>
          Title
          <input value={title} maxLength={MAX_TITLE} onChange={(e) => setTitle(e.target.value)} />
        </label>
        <label>
          Brief
          <textarea
            rows={4}
            value={brief}
            maxLength={MAX_BRIEF}
            onChange={(e) => setBrief(e.target.value)}
          />
        </label>
      </div>
      <button type="submit" disabled={!ready || build.isPending}>
        {build.isPending ? "Building…" : "Build prompt"}
      </button>
      {build.error && <p role="alert">{build.error.message}</p>}
      {result && (
        <>
          <h3 className="kicker">Passages found ({result.passages.length})</h3>
          {result.passages.length === 0 ? (
            <p className="empty">
              No passage came back: nothing is embedded yet, the embedder did not answer in time, or
              no shared page is near this task. The delegate gets the brief alone.
            </p>
          ) : (
            <ol className="chunks">
              {result.passages.map((passage, index) => (
                <li key={index}>
                  <span className="meta mono">{passage.path}</span>
                  <pre className="text mono">{passage.text}</pre>
                </li>
              ))}
            </ol>
          )}
          <h3 className="kicker">Prompt</h3>
          <p className="hint">
            {result.prompt.length} of {result.budget} characters. The fence names carry a random id
            in a real prompt.
          </p>
          <pre className="text mono digest" aria-label="Prompt">
            {result.prompt}
          </pre>
        </>
      )}
    </form>
  );
}
