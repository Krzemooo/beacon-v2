import { useId, useState, type KeyboardEvent, type ReactNode } from "react";
import { Link } from "react-router";
import type { MemoryExclusion, MemoryKind } from "../../../api/kb";
import {
  NO_FILTERS,
  useKnowledgeInventory,
  useMemory,
  useMemoryChunk,
  useMemorySearch,
  type MemoryFilters,
  type Since,
} from "../../../kb";
import { ago } from "../../../sessions";
import { ExplorerLayout, useExplorerParams, useListNav } from "./Explorer";
import { EXCLUSIONS, KIND_LABELS, MEMORY_KINDS, sourceLink, splitChunk } from "./memory";

// The server's bound for a query (MAX_QUERY in backend/src/beacon/api/knowledge.py).
const MAX_QUERY = 500;

// The search's `mode` in words; an unknown one is shown as the server sent it.
const MODES: Record<string, string> = {
  hybrid: "Hybrid: by meaning and by words",
  text_only: "Full text only: by words",
};

/** One row of the list: a chunk from the newest-first list or a search hit. */
interface Row {
  id: number;
  kind: MemoryKind;
  text: string;
  at: string;
  score?: number;
  embedded?: boolean;
  visibility?: string | null;
  excluded?: MemoryExclusion[];
}

// Any filter narrows the list (the empty sentence and "Clear filters" depend on it).
function isFiltered(filters: MemoryFilters): boolean {
  return (
    filters.kinds.length > 0 ||
    filters.skipped !== null ||
    filters.embedded !== null ||
    filters.since !== "any"
  );
}

/**
 * The project's retrieval memory: filters, the chunks (or what a search finds),
 * and the picked chunk in full. Filters other than the kind narrow the list;
 * the search, like the chat's, takes the kind only.
 */
export function MemoryBrowser({ slug, nav }: { slug: string; nav: ReactNode }) {
  const { item, setItem } = useExplorerParams();
  const [filters, setFilters] = useState<MemoryFilters>(NO_FILTERS);
  const queryId = useId();
  const [draft, setDraft] = useState("");
  // The query that was searched for; null shows the newest-first list.
  const [searched, setSearched] = useState<string | null>(null);
  const list = useMemory(slug, filters, searched === null);
  const search = useMemorySearch(slug, searched, filters.kinds);

  const rows: Row[] =
    searched === null
      ? (list.data?.pages.flatMap((page) => page.chunks) ?? []).map((chunk) => ({
          id: chunk.id,
          kind: chunk.kind,
          text: chunk.preview,
          at: chunk.source_at,
          embedded: chunk.embedded,
          visibility: chunk.visibility,
          excluded: chunk.excluded,
        }))
      : (search.data?.hits ?? []).map((hit) => ({
          id: hit.id,
          kind: hit.kind,
          text: hit.content,
          at: hit.source_at,
          score: hit.score,
        }));
  const ids = rows.map((row) => String(row.id));
  const listNav = useListNav(ids, item, setItem);
  const selected = item !== null && /^\d+$/.test(item) ? Number(item) : null;

  const listBody = (() => {
    const query = searched === null ? list : search;
    if (query.error && !(searched === null && list.isFetchNextPageError)) {
      return <p role="alert">{query.error.message}</p>;
    }
    if (query.isPending) return <p className="empty">Loading…</p>;
    if (rows.length === 0) {
      return (
        <p className="empty">
          {searched !== null
            ? "Nothing found: no kept chunk matches, or every match is one search skips."
            : isFiltered(filters)
              ? "No chunk passes these filters."
              : "Nothing is kept yet: chunks are cut as sessions run, tasks finish and entries are written."}
        </p>
      );
    }
    return (
      <ol className="kn-items" ref={listNav.list}>
        {rows.map((row) => (
          <li key={row.id}>
            <ChunkItem
              slug={slug}
              row={row}
              selected={selected === row.id}
              onSelect={() => setItem(String(row.id))}
              onKeyDown={(event) => listNav.onKeyDown(event, String(row.id))}
            />
          </li>
        ))}
      </ol>
    );
  })();

  return (
    <ExplorerLayout
      label="Memory"
      nav={nav}
      open={selected !== null}
      onBack={() => setItem(null)}
      facets={
        <MemoryFacets
          slug={slug}
          filters={filters}
          searching={searched !== null}
          onChange={setFilters}
        />
      }
      list={
        <>
          <div className="kn-list-head">
            <form
              role="search"
              aria-label="Search the memory"
              className="kn-search"
              onSubmit={(event) => {
                event.preventDefault();
                setSearched(draft.trim());
              }}
            >
              <label className="visually-hidden" htmlFor={queryId}>
                Search like the chat
              </label>
              <input
                id={queryId}
                type="search"
                placeholder="Search like the chat"
                value={draft}
                maxLength={MAX_QUERY}
                onChange={(e) => setDraft(e.target.value)}
              />
              <button type="submit" disabled={draft.trim() === ""}>
                Search
              </button>
              {searched !== null && (
                <button
                  type="button"
                  className="btn-ghost"
                  onClick={() => {
                    setSearched(null);
                    setDraft("");
                  }}
                >
                  Clear
                </button>
              )}
            </form>
            <p className="meta">
              {searched === null
                ? `Newest first · ${rows.length} loaded`
                : search.data
                  ? `${search.data.hits.length} hits · ${MODES[search.data.mode] ?? search.data.mode}${
                      search.data.note ? `. ${search.data.note}` : ""
                    }`
                  : "Searching…"}
            </p>
          </div>
          <div className="kn-scroll">
            {listBody}
            {searched === null && list.hasNextPage && (
              <div className="kn-more">
                <button
                  type="button"
                  disabled={list.isFetchingNextPage}
                  onClick={() => list.fetchNextPage()}
                >
                  {list.isFetchingNextPage ? "Loading…" : "Load more"}
                </button>
                {list.isFetchNextPageError && <p role="alert">{list.error?.message}</p>}
              </div>
            )}
          </div>
        </>
      }
      detail={
        selected === null ? (
          <p className="empty">Pick a chunk to read it in full.</p>
        ) : (
          <ChunkPanel slug={slug} id={selected} onNewer={listNav.previous} onOlder={listNav.next} />
        )
      }
    />
  );
}

function ChunkItem({
  slug,
  row,
  selected,
  onSelect,
  onKeyDown,
}: {
  slug: string;
  row: Row;
  selected: boolean;
  onSelect: () => void;
  onKeyDown: (event: KeyboardEvent<HTMLButtonElement>) => void;
}) {
  const { title, body } = splitChunk(row.text, slug);
  return (
    <button
      type="button"
      className="kn-item"
      data-item={row.id}
      aria-current={selected ? "true" : undefined}
      onClick={onSelect}
      onKeyDown={onKeyDown}
    >
      <span className="kn-item-head">
        <span className={`kind-dot kind-${row.kind}`} aria-hidden="true" />
        <span className="kn-item-title">{title}</span>
        <span className="meta mono">
          <span className="visually-hidden">Chunk </span>#{row.id}
        </span>
        <span className="spacer" />
        {row.score !== undefined && <span className="meta mono">{row.score.toFixed(3)}</span>}
        <time className="meta" dateTime={row.at}>
          {ago(row.at)}
        </time>
      </span>
      <span className="kn-item-body">{body}</span>
      {(Boolean(row.excluded?.length) || row.embedded === false || Boolean(row.visibility)) && (
        <span className="kn-item-tags">
          {row.visibility && <span className="chip">{row.visibility}</span>}
          {row.embedded === false && (
            <span className="chip chip-stale">waiting for the worker</span>
          )}
          {row.excluded?.map((reason) => (
            <span key={reason} className="chip chip-quarantined" title={EXCLUSIONS[reason].why}>
              {EXCLUSIONS[reason].label}
            </span>
          ))}
        </span>
      )}
    </button>
  );
}

/** The filters. Counts are the project's totals, from the inventory. */
function MemoryFacets({
  slug,
  filters,
  searching,
  onChange,
}: {
  slug: string;
  filters: MemoryFilters;
  searching: boolean;
  onChange: (filters: MemoryFilters) => void;
}) {
  const inventory = useKnowledgeInventory(slug).data;
  const totals = new Map(inventory?.memory.map((row) => [row.kind, row]));
  const sum = (pick: (row: { total: number; pending: number; skipped: number }) => number) =>
    [...totals.values()].reduce((a, row) => a + pick(row), 0);
  // The kinds the project has; every kind until the inventory is in.
  const kinds = inventory ? MEMORY_KINDS.filter((kind) => totals.has(kind)) : MEMORY_KINDS;
  const total = sum((row) => row.total);
  const skipped = sum((row) => row.skipped);
  const pending = sum((row) => row.pending);
  const counted = inventory !== undefined;

  return (
    <div className="kn-facet-groups">
      <fieldset>
        <legend>Kind</legend>
        {kinds.map((kind) => (
          <label key={kind} className="kn-facet">
            <input
              type="checkbox"
              checked={filters.kinds.includes(kind)}
              onChange={(e) =>
                onChange({
                  ...filters,
                  // In the filter's order, so the same ticks make the same request.
                  kinds: MEMORY_KINDS.filter((k) =>
                    k === kind ? e.target.checked : filters.kinds.includes(k),
                  ),
                })
              }
            />
            <span className={`kind-dot kind-${kind}`} aria-hidden="true" />
            {KIND_LABELS[kind]}
            {counted && <span className="kn-count">{totals.get(kind)?.total ?? 0}</span>}
          </label>
        ))}
      </fieldset>
      {/* A search ranks by the query and takes the kind only. */}
      <fieldset disabled={searching} className="kn-facet-set">
        <Choice
          legend="Search"
          value={filters.skipped}
          options={[
            [null, "Any", undefined],
            [false, "Found by search", counted ? total - skipped : undefined],
            [true, "Skipped by search", counted ? skipped : undefined],
          ]}
          onChange={(skippedValue) => onChange({ ...filters, skipped: skippedValue })}
        />
        <Choice
          legend="Embedding"
          value={filters.embedded}
          options={[
            [null, "Any", undefined],
            [true, "Embedded", counted ? total - pending : undefined],
            [false, "Waiting for the worker", counted ? pending : undefined],
          ]}
          onChange={(embedded) => onChange({ ...filters, embedded })}
        />
        <Choice<Since>
          legend="From"
          value={filters.since}
          options={[
            ["any", "Any time", undefined],
            ["day", "Last 24 h", undefined],
            ["week", "Last 7 days", undefined],
          ]}
          onChange={(since) => onChange({ ...filters, since })}
        />
        {searching && <p className="hint">A search filters by kind only.</p>}
      </fieldset>
      {isFiltered(filters) && (
        <button type="button" className="btn-link" onClick={() => onChange(NO_FILTERS)}>
          Clear filters
        </button>
      )}
    </div>
  );
}

/** One radio group: a value per option, with its label and an optional count. */
function Choice<T>({
  legend,
  value,
  options,
  onChange,
}: {
  legend: string;
  value: T;
  options: [T, string, number | undefined][];
  onChange: (value: T) => void;
}) {
  const name = useId();
  return (
    <fieldset>
      <legend>{legend}</legend>
      {options.map(([option, label, count]) => (
        <label key={label} className="kn-facet">
          <input
            type="radio"
            name={name}
            checked={value === option}
            onChange={() => onChange(option)}
          />
          {label}
          {count !== undefined && <span className="kn-count">{count}</span>}
        </label>
      ))}
    </fieldset>
  );
}

function ChunkPanel({
  slug,
  id,
  onNewer,
  onOlder,
}: {
  slug: string;
  id: number;
  onNewer: (() => void) | null;
  onOlder: (() => void) | null;
}) {
  const query = useMemoryChunk(slug, id);
  const data = query.data;
  const link = data?.source ? sourceLink(slug, data.source) : null;
  const { title, body } = data ? splitChunk(data.content, slug) : { title: "", body: "" };
  return (
    <article className="kn-panel" aria-label={`Chunk ${id}`}>
      <div className="kn-panel-head">
        {data && (
          <span className="chip">
            <span className={`kind-dot kind-${data.kind}`} aria-hidden="true" />
            {KIND_LABELS[data.kind]}
          </span>
        )}
        <h3 className="mono">Chunk #{id}</h3>
        <span className="spacer" />
        <button type="button" className="btn-sm" disabled={!onNewer} onClick={() => onNewer?.()}>
          ↑ Newer
        </button>
        <button type="button" className="btn-sm" disabled={!onOlder} onClick={() => onOlder?.()}>
          ↓ Older
        </button>
      </div>
      {query.error && <p role="alert">{query.error.message}</p>}
      {query.isPending && <p className="empty">Loading…</p>}
      {data && (
        <>
          <dl className="facts">
            <dt>From</dt>
            <dd>
              {title}
              {link && (
                <>
                  {" · "}
                  <Link to={link.to}>{link.label}</Link>
                </>
              )}
            </dd>
            <dt>When</dt>
            <dd>
              <time dateTime={data.source_at}>{ago(data.source_at)} ago</time>
            </dd>
            <dt>Embedding</dt>
            <dd>{data.embedded ? "embedded" : "waiting for the worker"}</dd>
            <dt>Search</dt>
            <dd>
              {data.excluded.length === 0
                ? "found by search"
                : data.excluded.map((reason) => <p key={reason}>{EXCLUSIONS[reason].why}</p>)}
            </dd>
            {data.visibility && (
              <>
                <dt>Visibility</dt>
                <dd>{data.visibility}</dd>
              </>
            )}
            {data.source?.kind === "kb_page" && (
              <>
                <dt>Page</dt>
                <dd className="mono">{data.source.ref}</dd>
              </>
            )}
          </dl>
          <pre className="text mono digest" aria-label={`Text of chunk ${id}`}>
            {body}
          </pre>
          {data.truncated && (
            <p className="hint">The text is cut short here; the source has the rest.</p>
          )}
        </>
      )}
    </article>
  );
}
