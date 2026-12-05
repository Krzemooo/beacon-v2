import { useMutation } from "@tanstack/react-query";
import { type CurrentItem, ledgerApi } from "../../api/ledger";
import { authorLabel, useLedgerCurrent, useRefreshLedger } from "../../ledger";

/**
 * The compacted view: per subject, the decision a human accepted and the
 * proposal waiting to replace it. Agents' digests open with the same list.
 */
export function CurrentTab({ slug }: { slug: string }) {
  const query = useLedgerCurrent(slug);
  // Only subjects that are decided or being decided; the projection also
  // tracks other types, which the ledger list shows.
  const items = (query.data ?? []).filter((item) => item.accepted || item.pending);

  return (
    <div className="card">
      <div className="card-header">
        <h2 className="card-title">Current decisions and conventions</h2>
        {items.length > 0 && <span className="kicker">{items.length} subjects</span>}
      </div>
      {query.error && <p role="alert">{query.error.message}</p>}
      {query.isPending ? (
        <p className="empty">Loading…</p>
      ) : items.length === 0 ? (
        <p className="empty">Nothing decided yet.</p>
      ) : (
        <div className="table-wrap">
          <table className="stack">
            <thead>
              <tr>
                <th>Subject</th>
                <th>Accepted</th>
                <th>Proposed</th>
                <th>KB</th>
              </tr>
            </thead>
            <tbody>
              {items.map((item) => (
                <Row key={item.subject} slug={slug} item={item} />
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function Row({ slug, item }: { slug: string; item: CurrentItem }) {
  const refresh = useRefreshLedger();
  const decide = useMutation({
    mutationFn: (verdict: "accept" | "reject") => ledgerApi[verdict](slug, item.pending!.id),
    onSuccess: refresh,
  });
  return (
    <tr>
      <td className="mono head">{item.subject}</td>
      <td className="cell-message full" data-label="Accepted">
        {item.accepted ? `#${item.accepted.seq} ${item.accepted.summary}` : "—"}
      </td>
      <td className="cell-message full" data-label="Proposed">
        {item.pending ? (
          <>
            #{item.pending.seq} {item.pending.summary}{" "}
            <span className="hint">({authorLabel(item.pending)})</span>{" "}
            <button
              type="button"
              className="btn-primary btn-sm"
              disabled={decide.isPending}
              onClick={() => decide.mutate("accept")}
            >
              Accept
            </button>{" "}
            <button
              type="button"
              className="btn-danger btn-sm"
              disabled={decide.isPending}
              onClick={() => decide.mutate("reject")}
            >
              Reject
            </button>
            {decide.error && <span role="alert"> {decide.error.message}</span>}
          </>
        ) : (
          "—"
        )}
      </td>
      <td className="mono inline" data-label="KB">{item.kb_ref ?? "—"}</td>
    </tr>
  );
}
