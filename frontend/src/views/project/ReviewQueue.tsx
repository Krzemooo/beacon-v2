import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";
import { type ReviewItem, ledgerApi } from "../../api/ledger";
import { authorLabel, bodyText, useRefreshLedger, useReviewQueue } from "../../ledger";
import { ago } from "../../sessions";

/** The proposals waiting for a human, in every project or in one. */
export function ReviewQueue({ slug }: { slug?: string }) {
  const query = useReviewQueue();
  const items = (query.data ?? []).filter((item) => !slug || item.project === slug);

  return (
    <div className="panel">
      <h2>Review queue</h2>
      <p className="hint">
        Decisions and conventions agents proposed. Only you can accept or reject them; either way
        Beacon appends a new entry, nothing is edited.
      </p>
      {query.error && <p role="alert">{query.error.message}</p>}
      {items.length === 0 ? (
        <p className="empty">Nothing waits for review.</p>
      ) : (
        <ul className="ledger-list">
          {items.map((item) => (
            <ReviewCard key={item.proposal.id} item={item} showProject={!slug} />
          ))}
        </ul>
      )}
    </div>
  );
}

function ReviewCard({ item, showProject }: { item: ReviewItem; showProject: boolean }) {
  const refresh = useRefreshLedger();
  const [reason, setReason] = useState("");
  const { proposal, accepted } = item;
  const decide = useMutation({
    mutationFn: (verdict: "accept" | "reject") =>
      ledgerApi[verdict](item.project, proposal.id, reason.trim() || undefined),
    onSuccess: refresh,
  });
  const body = bodyText(proposal);

  return (
    <li className="card">
      <div className="card-title">
        {showProject && (
          <Link className="chip chip-project" to={`/projects/${item.project}?tab=ledger`}>
            {item.project}
          </Link>
        )}
        <span className="chip chip-ledger">{proposal.type}</span>
        <strong className="mono">{item.subject}</strong>: {proposal.summary}
      </div>
      <div className="card-meta">
        #{proposal.seq} · {authorLabel(proposal)} · {ago(proposal.provenance.time)} ago
        {proposal.confidence && ` · confidence ${proposal.confidence}`}
      </div>
      {body && <pre className="text">{body}</pre>}
      {accepted && (
        <p className="hint">
          Replaces #{accepted.seq}: {accepted.summary}
        </p>
      )}
      <div className="row-form">
        <input
          aria-label={`Reason for ${item.subject}`}
          placeholder="Reason (optional)"
          value={reason}
          maxLength={500}
          onChange={(e) => setReason(e.target.value)}
        />
        <button type="button" disabled={decide.isPending} onClick={() => decide.mutate("accept")}>
          Accept
        </button>
        <button
          type="button"
          className="danger"
          disabled={decide.isPending}
          onClick={() => decide.mutate("reject")}
        >
          Reject
        </button>
      </div>
      {decide.error && <p role="alert">{decide.error.message}</p>}
    </li>
  );
}
