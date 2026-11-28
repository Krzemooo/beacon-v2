import { useMutation, useQueryClient } from "@tanstack/react-query";
import { chatApi, type Proposal } from "../api/chat";
import { chatKey } from "../chat";

const STATUS_TEXT: Record<string, string> = {
  pending: "waiting for you",
  approved: "approved, running",
  rejected: "rejected",
  denied: "denied by policy",
  executed: "done",
  failed: "failed",
  expired: "expired",
};

/**
 * One action the model asked for (ADR-034): what it would do, under which
 * policy, and, while it is pending, the Approve / Reject buttons. Nothing
 * here runs anything by itself: the server's atomic claim decides, so a
 * second click (or another tab) gets a 409, shown as an error.
 */
export function ProposalCard({ proposal }: { proposal: Proposal }) {
  const queryClient = useQueryClient();
  const decide = useMutation({
    mutationFn: (approve: boolean) =>
      approve ? chatApi.approve(proposal.proposal_id) : chatApi.reject(proposal.proposal_id),
    onSettled: () => queryClient.invalidateQueries({ queryKey: chatKey }),
  });
  const pending = proposal.status === "pending";
  const fields = Object.entries(proposal.payload).filter(([, v]) => v !== null && v !== "");

  return (
    <article
      className={`proposal proposal-${proposal.status}`}
      aria-label={`Proposal: ${proposal.action}`}
    >
      <header>
        <span className="chip chip-tool-call">{proposal.action}</span>
        <span className={`chip chip-proposal-${proposal.status}`}>
          {STATUS_TEXT[proposal.status] ?? proposal.status}
        </span>
        <span className="hint">policy: {proposal.policy}</span>
        {proposal.read_untrusted && (
          <span
            className="badge"
            title={
              "This turn read text reported by sessions. Such text can try to steer the " +
              "model, so nothing it proposes runs without your click, whatever the policy."
            }
          >
            this turn read session text
          </span>
        )}
      </header>
      <dl className="facts">
        {fields.map(([key, value]) => (
          <div key={key}>
            <dt>{key}</dt>
            {/* Plain text: React escapes it, so a payload cannot inject markup. */}
            <dd>{typeof value === "string" ? value : JSON.stringify(value)}</dd>
          </div>
        ))}
      </dl>
      {proposal.error && (
        <p className="banner" role="alert">
          {proposal.error}
        </p>
      )}
      {proposal.result && (
        <details>
          <summary>Result</summary>
          <pre className="text">{JSON.stringify(proposal.result, null, 2)}</pre>
        </details>
      )}
      {decide.error && <p role="alert">{decide.error.message}</p>}
      {pending && (
        <div className="proposal-actions">
          <button type="button" disabled={decide.isPending} onClick={() => decide.mutate(true)}>
            Approve
          </button>
          <button type="button" disabled={decide.isPending} onClick={() => decide.mutate(false)}>
            Reject
          </button>
          <span className="hint">expires {new Date(proposal.expires_at).toLocaleString()}</span>
        </div>
      )}
    </article>
  );
}
