import { useAudit } from "../queries";

export function AuditView() {
  const query = useAudit();
  const rows = query.data?.pages.flat() ?? [];

  return (
    <section>
      <div className="bar">
        <h2>Audit log</h2>
      </div>
      {query.error && <p role="alert">{query.error.message}</p>}
      {rows.length === 0 && !query.isPending ? (
        <p className="empty">Nothing has been recorded yet.</p>
      ) : (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Time</th>
                <th>Actor</th>
                <th>Action</th>
                <th>Target</th>
                <th>Outcome</th>
                <th>Payload digest</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr key={row.id}>
                  <td>
                    <time dateTime={row.at}>{new Date(row.at).toLocaleString()}</time>
                  </td>
                  <td>
                    {row.actor_kind}:{row.actor_id}
                  </td>
                  <td>{row.action}</td>
                  <td className="mono">{row.target ?? "—"}</td>
                  <td>{row.outcome}</td>
                  <td className="mono" title={row.payload_digest ?? undefined}>
                    {row.payload_digest ? compact(row.payload_digest) : "—"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {query.hasNextPage && (
        <p>
          <button
            type="button"
            disabled={query.isFetchingNextPage}
            onClick={() => query.fetchNextPage()}
          >
            Load older
          </button>
        </p>
      )}
    </section>
  );
}

// The digest can be long; the full text stays in the tooltip.
function compact(text: string, max = 60) {
  return text.length > max ? `${text.slice(0, max)}…` : text;
}
