import { useId, type ReactNode } from "react";
import { Link } from "react-router";
import { useKnowledgeInventory } from "../../../kb";
import { ago } from "../../../sessions";
import { countsLine, KIND_LABELS } from "./memory";

/** Counts of everything Beacon keeps for the project, each row linked to where it is listed. */
export function InventoryCard({ slug }: { slug: string }) {
  const titleId = useId();
  const query = useKnowledgeInventory(slug);
  const data = query.data;
  const project = `/projects/${encodeURIComponent(slug)}`;

  return (
    <section className="card" aria-labelledby={titleId}>
      <div className="card-header">
        <h2 className="card-title" id={titleId}>
          What Beacon keeps
        </h2>
      </div>
      <p className="hint">
        What Beacon stores for this project, and the memory the chat searches: chunks of
        transcripts, task results, ledger entries and shared KB pages.
      </p>
      {query.error && <p role="alert">{query.error.message}</p>}
      {query.isPending && <p className="empty">Loading…</p>}
      {data && !data.embedding_enabled && (
        <p className="hint">
          Embedding is off (<code>BEACON_AI_EMBED_MODEL</code>): chunks stay pending and search
          matches words only.
        </p>
      )}
      {data && (
        <div className="table-wrap">
          <table className="stack">
            <thead>
              <tr>
                <th>What</th>
                <th>Count</th>
                <th>Details</th>
                <th>Latest</th>
              </tr>
            </thead>
            <tbody>
              <InventoryRow
                name={<Link to={project}>Sessions</Link>}
                count={data.sessions.total}
                latest={data.sessions.last_seen_at}
              />
              <InventoryRow
                name={<Link to={`/tasks?project=${encodeURIComponent(slug)}`}>Tasks</Link>}
                count={Object.values(data.tasks.by_status).reduce((a, b) => a + b, 0)}
                details={countsLine(data.tasks.by_status)}
              />
              <InventoryRow
                name={<Link to={`${project}?tab=ledger`}>Ledger</Link>}
                count={Object.values(data.ledger.by_visibility).reduce((a, b) => a + b, 0)}
                details={[
                  countsLine(data.ledger.by_visibility),
                  data.ledger.retracted > 0 ? `${data.ledger.retracted} retracted` : "",
                ]
                  .filter(Boolean)
                  .join(" · ")}
              />
              <InventoryRow
                name={<Link to={`${project}?tab=kb`}>KB pages</Link>}
                count={data.kb_pages.shared + data.kb_pages.not_shared}
                details={`${data.kb_pages.shared} shared · ${data.kb_pages.not_shared} not shared`}
              />
              {data.memory.map((row) => (
                <InventoryRow
                  key={row.kind}
                  name={`${KIND_LABELS[row.kind]} chunks`}
                  count={row.total}
                  details={`${row.embedded} embedded · ${row.pending} pending`}
                  latest={row.newest_at}
                />
              ))}
            </tbody>
          </table>
        </div>
      )}
      {data && data.memory.length === 0 && (
        <p className="hint">
          No memory yet: chunks are cut as sessions run, tasks finish and entries are written.
        </p>
      )}
      {data && data.memory_without_project > 0 && (
        <p className="hint">
          Besides these, {data.memory_without_project} chunk
          {data.memory_without_project === 1 ? " belongs" : "s belong"} to no project (chat
          summaries): counted here, not listed.
        </p>
      )}
    </section>
  );
}

function InventoryRow({
  name,
  count,
  details,
  latest,
}: {
  name: ReactNode;
  count: number;
  details?: string;
  latest?: string | null;
}) {
  return (
    <tr>
      <td className="head">{name}</td>
      <td data-label="Count">{count}</td>
      <td className="inline">{details || "—"}</td>
      <td className="inline" data-label="Latest">
        {latest ? <time dateTime={latest}>{ago(latest)} ago</time> : "—"}
      </td>
    </tr>
  );
}
