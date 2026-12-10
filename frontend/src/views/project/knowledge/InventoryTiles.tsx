import type { ReactNode } from "react";
import { Link } from "react-router";
import type { KnowledgeInventory } from "../../../api/kb";
import { useKnowledgeInventory } from "../../../kb";
import { ago } from "../../../sessions";
import { countsLine, KIND_LABELS } from "./memory";

/**
 * Counts of everything Beacon keeps for the project, one tile each, the label
 * linked to where it is listed. The bars repeat the words under them (a share
 * of the whole), so they are hidden from screen readers.
 */
export function InventoryTiles({ slug, action }: { slug: string; action: ReactNode }) {
  const query = useKnowledgeInventory(slug);
  const data = query.data;
  const project = `/projects/${encodeURIComponent(slug)}`;

  return (
    <section className="kn-tiles" aria-label="What Beacon keeps">
      {query.error && <p role="alert">{query.error.message}</p>}
      {query.isPending && <p className="empty">Loading…</p>}
      {data && (
        <>
          <Tile label={<Link to={project}>Sessions</Link>} value={data.sessions.total}>
            {data.sessions.last_seen_at ? (
              <>
                last seen{" "}
                <time dateTime={data.sessions.last_seen_at}>
                  {ago(data.sessions.last_seen_at)} ago
                </time>
              </>
            ) : (
              "none seen yet"
            )}
          </Tile>
          <TasksTile slug={slug} byStatus={data.tasks.by_status} />
          <LedgerTile project={project} ledger={data.ledger} />
          <KbPagesTile project={project} pages={data.kb_pages} />
          <MemoryTile data={data} />
          <div className="kn-tiles-action">{action}</div>
        </>
      )}
      {data && !data.embedding_enabled && (
        <p className="hint kn-tiles-note">
          Embedding is off (<code>BEACON_AI_EMBED_MODEL</code>): chunks stay pending and search
          matches words only.
        </p>
      )}
      {data && data.memory_without_project > 0 && (
        <p className="hint kn-tiles-note">
          Besides these, {data.memory_without_project} chunk
          {data.memory_without_project === 1 ? " belongs" : "s belong"} to no project (chat
          summaries): counted here, not listed.
        </p>
      )}
    </section>
  );
}

function Tile({
  label,
  value,
  extra,
  meter,
  children,
}: {
  label: ReactNode;
  value: number;
  extra?: ReactNode;
  meter?: ReactNode;
  children: ReactNode;
}) {
  return (
    <div className="card kn-tile">
      <h3 className="kicker">{label}</h3>
      <p className="kn-value">
        {value}
        {extra && <small>{extra}</small>}
      </p>
      {meter}
      <p className="meta">{children}</p>
    </div>
  );
}

/** A bar split into parts, each `share` of the whole, coloured by its class. */
function Meter({ parts }: { parts: { key: string; share: number; className: string }[] }) {
  return (
    <span className="kn-meter" aria-hidden="true">
      {parts.map((part) => (
        <span key={part.key} className={part.className} style={{ width: `${part.share * 100}%` }} />
      ))}
    </span>
  );
}

function TasksTile({ slug, byStatus }: { slug: string; byStatus: Record<string, number> }) {
  const total = Object.values(byStatus).reduce((a, b) => a + b, 0);
  return (
    <Tile
      label={<Link to={`/tasks?project=${encodeURIComponent(slug)}`}>Tasks</Link>}
      value={total}
      meter={
        total > 0 && (
          <Meter
            parts={Object.entries(byStatus).map(([status, count]) => ({
              key: status,
              share: count / total,
              // The status colours of TaskStatusChip (`--tone`).
              className: `task-${status}`,
            }))}
          />
        )
      }
    >
      {countsLine(byStatus) || "none yet"}
    </Tile>
  );
}

function LedgerTile({
  project,
  ledger,
}: {
  project: string;
  ledger: KnowledgeInventory["ledger"];
}) {
  const total = Object.values(ledger.by_visibility).reduce((a, b) => a + b, 0);
  const details = [
    countsLine(ledger.by_visibility),
    ledger.retracted > 0 ? `${ledger.retracted} retracted` : "",
  ]
    .filter(Boolean)
    .join(" · ");
  return (
    <Tile label={<Link to={`${project}?tab=ledger`}>Ledger</Link>} value={total}>
      {details || "no entries yet"}
    </Tile>
  );
}

function KbPagesTile({
  project,
  pages,
}: {
  project: string;
  pages: KnowledgeInventory["kb_pages"];
}) {
  const total = pages.shared + pages.not_shared;
  return (
    <Tile
      label={<Link to={`${project}?tab=kb`}>KB pages</Link>}
      value={pages.shared}
      extra={`of ${total} shared`}
      meter={
        total > 0 && (
          <Meter
            parts={[
              {
                key: "shared",
                share: pages.shared / total,
                className: "kn-accent",
              },
            ]}
          />
        )
      }
    >
      {pages.not_shared} not shared, not kept
    </Tile>
  );
}

function MemoryTile({ data }: { data: KnowledgeInventory }) {
  const sum = (pick: (row: KnowledgeInventory["memory"][number]) => number) =>
    data.memory.reduce((a, row) => a + pick(row), 0);
  const total = sum((row) => row.total);
  const pending = sum((row) => row.pending);
  const skipped = sum((row) => row.skipped);
  return (
    <Tile
      label="Memory chunks"
      value={total}
      extra={total > 0 && pending === 0 ? "all embedded" : undefined}
      meter={
        total > 0 && (
          <Meter
            parts={data.memory.map((row) => ({
              key: row.kind,
              share: row.total / total,
              className: `kind-${row.kind}`,
            }))}
          />
        )
      }
    >
      {total === 0 ? (
        "No memory yet: chunks are cut as sessions run, tasks finish and entries are written."
      ) : (
        <>
          {data.memory.map((row) => (
            <span key={row.kind} className="kn-legend">
              <span className={`kind-dot kind-${row.kind}`} aria-hidden="true" />
              {KIND_LABELS[row.kind]} {row.total}
            </span>
          ))}
          {pending > 0 && <span className="kn-legend">{pending} waiting for the worker</span>}
          {skipped > 0 && <span className="kn-legend">{skipped} skipped by search</span>}
        </>
      )}
    </Tile>
  );
}
