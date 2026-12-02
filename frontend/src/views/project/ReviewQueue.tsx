import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";
import { kbApi } from "../../api/kb";
import { type ReviewItem, ledgerApi } from "../../api/ledger";
import {
  CheckIcon,
  CheckSquareIcon,
  FileIcon,
  ListIcon,
  LockIcon,
  XIcon,
} from "../../components/icons";
import { authorLabel, bodyText, useRefreshLedger, useReviewQueue } from "../../ledger";
import { ago } from "../../sessions";

/**
 * The proposals waiting for a human, in every project or in one.
 * Used by the Review page (no slug) and by a project's Review tab (slug).
 */
export function ReviewQueue({ slug }: { slug?: string }) {
  const query = useReviewQueue();
  const items = (query.data ?? []).filter((item) => !slug || item.project === slug);

  return (
    <section className="review">
      <div className="review-head">
        <h2>Review queue</h2>
        {query.data && <span className="badge">{items.length}</span>}
      </div>
      <p className="hint">
        Decisions and conventions agents proposed. Only you can accept or reject them; either way
        Beacon appends a new entry, nothing is edited.
      </p>

      <div className="review-layout">
        <div className="review-main">
          {query.error ? (
            <p role="alert">{query.error.message}</p>
          ) : query.isPending ? (
            <p className="hint">Loading the review queue…</p>
          ) : items.length === 0 ? (
            <>
              <p className="empty">Nothing waits for review.</p>
              <p className="hint">Proposed decisions and conventions appear here.</p>
            </>
          ) : (
            <ul className="ledger-list">
              {items.map((item) => (
                <ReviewCard key={item.proposal.id} item={item} showProject={!slug} />
              ))}
            </ul>
          )}
          <p className="review-foot hint">
            <CheckSquareIcon />
            Agents propose · only you decide
          </p>
        </div>

        <aside className="card review-aside" aria-labelledby="when-you-accept">
          <h3 id="when-you-accept">When you accept</h3>
          <ul className="review-steps">
            <li>
              <ListIcon />
              <span>Beacon appends a verdict entry; nothing is edited.</span>
            </li>
            <li>
              <FileIcon />
              <span>
                The next free ADR page is created in the project&apos;s knowledge-base space.
              </span>
            </li>
            <li>
              <LockIcon />
              <span>A page you edited is never overwritten: Beacon stops and asks.</span>
            </li>
          </ul>
        </aside>
      </div>
    </section>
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
  // The ADR page accepting would create (only when the project is linked to a KB).
  const preview = useMutation({ mutationFn: () => kbApi.adrPreview(item.project, proposal.seq) });

  return (
    <li className="card review-card">
      <div className="card-header">
        {showProject && (
          <Link
            className="chip chip-project"
            to={`/projects/${encodeURIComponent(item.project)}?tab=ledger`}
          >
            {item.project}
          </Link>
        )}
        <span className="chip review-kind">{proposal.type}</span>
        <span className="review-id">#{proposal.seq}</span>
      </div>

      <h3 className="review-title">
        <span className="mono review-key">{item.subject}</span>
        <span>{proposal.summary}</span>
      </h3>
      <p className="card-meta">
        {authorLabel(proposal)} · {ago(proposal.provenance.time)} ago
        {proposal.confidence && (
          <>
            {" · confidence "}
            <strong>{proposal.confidence}</strong>
          </>
        )}
      </p>
      {body && <p className="review-body">{body}</p>}
      {accepted && (
        <p className="review-replaces">
          <span className="kicker">Replaces</span>
          <span className="mono">#{accepted.seq}</span>
          <span>{accepted.summary}</span>
        </p>
      )}

      <div className="card-footer">
        <label className="review-reason">
          <span className="visually-hidden">Reason for {item.subject}</span>
          <input
            placeholder="Reason (optional)"
            value={reason}
            maxLength={500}
            onChange={(e) => setReason(e.target.value)}
          />
        </label>
        <button
          type="button"
          className="btn-primary"
          disabled={decide.isPending}
          onClick={() => decide.mutate("accept")}
        >
          <CheckIcon />
          Accept
        </button>
        <button
          type="button"
          className="btn-danger"
          disabled={decide.isPending}
          onClick={() => decide.mutate("reject")}
        >
          <XIcon />
          Reject
        </button>
        <button
          type="button"
          className="btn-outline review-preview-toggle"
          disabled={preview.isPending}
          onClick={() => (preview.data ? preview.reset() : preview.mutate())}
        >
          <FileIcon />
          {preview.data ? "Hide ADR page" : "Preview ADR page"}
        </button>
      </div>
      {decide.error && <p role="alert">{decide.error.message}</p>}
      {preview.error && <p role="alert">{preview.error.message}</p>}
      {preview.data && (
        <div className="review-preview">
          <p className="hint">
            Accepting creates <span className="mono">{preview.data.path}</span> (the number is taken
            when the page is written).
          </p>
          <pre className="text">{preview.data.markdown}</pre>
        </div>
      )}
    </li>
  );
}
