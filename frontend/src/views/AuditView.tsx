import type { ComponentType } from "react";
import { CheckIcon, LockIcon, RingIcon, XIcon } from "../components/icons";
import { useAudit } from "../queries";

// An outcome is a word with an icon, so it is not told by colour alone. The
// server's outcomes are ok, denied, error and refused; anything else reads as idle.
const OUTCOME_PILLS: Record<string, { tone: string; Icon: ComponentType }> = {
  ok: { tone: "pill-done", Icon: CheckIcon },
  error: { tone: "pill-error", Icon: XIcon },
  denied: { tone: "pill-waiting", Icon: LockIcon },
  refused: { tone: "pill-waiting", Icon: LockIcon },
};

function OutcomePill({ outcome }: { outcome: string }) {
  const { tone, Icon } = OUTCOME_PILLS[outcome] ?? { tone: "pill-idle", Icon: RingIcon };
  return (
    <span className={`pill ${tone}`}>
      <Icon />
      {outcome}
    </span>
  );
}

export function AuditView() {
  const query = useAudit();
  const rows = query.data?.pages.flat() ?? [];

  return (
    <section className="page">
      <div className="card">
        <div className="card-header">
          <h2 className="card-title">Audit log</h2>
          {rows.length > 0 && <span className="kicker">Newest first · {rows.length} loaded</span>}
        </div>
        {query.error && <p role="alert">{query.error.message}</p>}
        {query.isPending ? (
          <p className="empty">Loading…</p>
        ) : rows.length === 0 ? (
          query.error ? null : (
            <p className="empty">Nothing has been recorded yet.</p>
          )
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
                    <td className="nowrap">
                      <time dateTime={row.at}>{new Date(row.at).toLocaleString()}</time>
                    </td>
                    <td className="mono">
                      {row.actor_kind}:{row.actor_id}
                    </td>
                    <td className="mono">{row.action}</td>
                    <td className="mono">{row.target ?? "—"}</td>
                    <td>
                      <OutcomePill outcome={row.outcome} />
                    </td>
                    <td className="mono digest-cell" title={row.payload_digest ?? undefined}>
                      {row.payload_digest ? compact(row.payload_digest) : "—"}
                    </td>
                  </tr>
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
              Load older
            </button>
          </div>
        )}
      </div>
    </section>
  );
}

// The digest can be long; the full text stays in the tooltip.
function compact(text: string, max = 60) {
  return text.length > max ? `${text.slice(0, max)}…` : text;
}
