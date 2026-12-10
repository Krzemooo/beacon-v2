import { useId, useState, type ReactNode } from "react";
import { useKnowledgePage, useProjectKnowledge } from "../../../kb";
import { ago } from "../../../sessions";
import { ExplorerLayout, useExplorerParams, useListNav } from "./Explorer";
import { pageGroups } from "./memory";

/**
 * The project's shared KB pages (the text a delegate may be offered), grouped
 * by folder, and the picked page's text and chunks.
 */
export function PagesBrowser({ slug, nav }: { slug: string; nav: ReactNode }) {
  const { item, setItem } = useExplorerParams();
  const [filter, setFilter] = useState("");
  const filterId = useId();
  const query = useProjectKnowledge(slug);
  const data = query.data;
  const needle = filter.trim().toLowerCase();
  const pages = (data?.pages ?? []).filter(
    (page) =>
      needle === "" ||
      page.path.toLowerCase().includes(needle) ||
      (page.title ?? "").toLowerCase().includes(needle),
  );
  const groups = pageGroups(pages);
  const listNav = useListNav(
    groups.flatMap((group) => group.pages.map((page) => page.path)),
    item,
    setItem,
  );
  const selected = data?.pages.find((page) => page.path === item) ?? null;

  const listBody = (() => {
    if (query.error) return <p role="alert">{query.error.message}</p>;
    if (!data) return <p className="empty">Loading…</p>;
    if (data.pages.length === 0) {
      return (
        <p className="empty">
          No page is shared yet. Add <code>visibility: shared</code> to a page&apos;s front matter
          in the KB; the next poll picks it up.
        </p>
      );
    }
    if (pages.length === 0) return <p className="empty">No shared page matches “{filter}”.</p>;
    return (
      <ol className="kn-items" ref={listNav.list}>
        {groups.map((group) => (
          <li key={group.folder}>
            <h4 className="kicker kn-group">
              {group.folder} · {group.pages.length}
            </h4>
            <ol className="kn-items">
              {group.pages.map((page) => {
                const waiting = page.chunks - page.embedded;
                return (
                  <li key={page.path}>
                    <button
                      type="button"
                      className="kn-item"
                      data-item={page.path}
                      aria-current={page.path === item ? "true" : undefined}
                      onClick={() => setItem(page.path)}
                      onKeyDown={(event) => listNav.onKeyDown(event, page.path)}
                    >
                      <span className="kn-item-head">
                        <span className="kn-item-title">{page.title ?? page.path}</span>
                        <span className="spacer" />
                        {page.shared_at && (
                          <time className="meta" dateTime={page.shared_at}>
                            {ago(page.shared_at)}
                          </time>
                        )}
                      </span>
                      <span className="kn-item-meta meta">
                        <span>{page.status ? `${page.kind} · ${page.status}` : page.kind}</span>
                        <span>{page.chars} chars</span>
                        <span>
                          {page.embedded} of {page.chunks} chunks embedded
                          {waiting > 0 && " (waiting for the worker)"}
                        </span>
                      </span>
                    </button>
                  </li>
                );
              })}
            </ol>
          </li>
        ))}
      </ol>
    );
  })();

  return (
    <ExplorerLayout
      label="Shared pages"
      nav={nav}
      open={selected !== null}
      onBack={() => setItem(null)}
      facets={
        <div className="kn-facet-groups">
          <p className="hint">
            Pages of this project&apos;s KB whose front matter says <code>visibility: shared</code>.
            Beacon keeps their text and offers passages of it to delegates with their task. No other
            page&apos;s text is kept.
          </p>
          {data && !data.embedding_enabled && (
            <p className="hint">
              Embeddings are off (<code>BEACON_AI_EMBED_MODEL</code>): nothing is offered to
              delegates until they are on.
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
      }
      list={
        <>
          <div className="kn-list-head">
            <div className="kn-search">
              <label className="visually-hidden" htmlFor={filterId}>
                Filter pages
              </label>
              <input
                id={filterId}
                type="search"
                placeholder="Filter by title or path"
                value={filter}
                onChange={(e) => setFilter(e.target.value)}
              />
            </div>
            {data && (
              <p className="meta">
                {data.shared_total > data.pages.length
                  ? `Showing ${data.pages.length} of ${data.shared_total} shared`
                  : `${data.shared_total} shared`}
              </p>
            )}
          </div>
          <div className="kn-scroll">{listBody}</div>
        </>
      }
      detail={
        selected === null ? (
          <p className="empty">Pick a page to read the text Beacon keeps.</p>
        ) : (
          <article className="kn-panel" aria-label={selected.title ?? selected.path}>
            <div className="kn-panel-head">
              <h3>{selected.title ?? selected.path}</h3>
              <span className="spacer" />
              <button
                type="button"
                className="btn-sm"
                disabled={!listNav.previous}
                onClick={() => listNav.previous?.()}
              >
                ↑ Previous
              </button>
              <button
                type="button"
                className="btn-sm"
                disabled={!listNav.next}
                onClick={() => listNav.next?.()}
              >
                ↓ Next
              </button>
            </div>
            <p className="meta mono">{selected.path}</p>
            <PageText slug={slug} path={selected.path} />
          </article>
        )
      }
    />
  );
}

function PageText({ slug, path }: { slug: string; path: string }) {
  const query = useKnowledgePage(slug, path);
  if (query.error) return <p role="alert">{query.error.message}</p>;
  if (!query.data) return <p className="empty">Loading…</p>;
  const { body, chunks } = query.data;
  return (
    <>
      <h4 className="kicker">Text kept</h4>
      <pre className="text mono digest" aria-label={`Text of ${path}`}>
        {body}
      </pre>
      <h4 className="kicker">
        {chunks.length} chunk{chunks.length === 1 ? "" : "s"}
      </h4>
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
