import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useId } from "react";
import { Link } from "react-router";
import { chatApi, type Proposal } from "../api/chat";
import { chatKey, shortTime } from "../chat";
import { ProposalFacts } from "./chat/ProposalFacts";
import { CheckIcon, ClockIcon, DotIcon, LockIcon, PauseIcon, XIcon } from "./icons";

// A title a person reads first; the action's own name stays next to it.
const ACTION_TITLE: Record<string, string> = {
  create_task: "Create a task",
  assign_task: "Assign a task to a session",
  answer_permission: "Let a session use a tool",
  ack_session: "Acknowledge a session's alert",
  send_to_session: "Send a message to a session",
  start_session: "Start a session",
  stop_session: "Stop a session",
};

// Status: a pill tone, an icon and a word (never the colour alone), and a
// line saying what it means for you.
const STATUS: Record<
  string,
  { tone: string; Icon: typeof CheckIcon; word: string; explain: string }
> = {
  pending: {
    tone: "waiting",
    Icon: PauseIcon,
    word: "waiting for you",
    explain:
      "Nothing runs until you approve. A second click, or another tab, gets an error " +
      "instead of running it twice.",
  },
  approved: {
    tone: "working",
    Icon: DotIcon,
    word: "approved, running",
    explain: "Approved; it is running now.",
  },
  executed: { tone: "done", Icon: CheckIcon, word: "executed", explain: "Approved and done." },
  rejected: { tone: "idle", Icon: XIcon, word: "rejected", explain: "Rejected; nothing ran." },
  denied: {
    tone: "error",
    Icon: LockIcon,
    word: "denied by policy",
    explain: "The policy for this action is deny: nothing ran, and the model was told not to retry.",
  },
  failed: { tone: "error", Icon: XIcon, word: "failed", explain: "It did not complete." },
  expired: {
    tone: "idle",
    Icon: ClockIcon,
    word: "expired",
    explain: "Nobody decided in time, so nothing ran.",
  },
};

/**
 * One action the model asked for (ADR-034): what it would do, under which
 * policy, and, while it is pending, the Approve / Reject buttons. Nothing
 * here runs anything by itself: the server's atomic claim decides, so a
 * second click (or another tab) gets a 409, shown as an error.
 */
export function ProposalCard({ proposal }: { proposal: Proposal }) {
  const queryClient = useQueryClient();
  const titleId = useId();
  const decide = useMutation({
    mutationFn: (approve: boolean) =>
      approve ? chatApi.approve(proposal.proposal_id) : chatApi.reject(proposal.proposal_id),
    onSettled: () => queryClient.invalidateQueries({ queryKey: chatKey }),
  });
  const pending = proposal.status === "pending";
  const status = STATUS[proposal.status];
  const StatusIcon = status?.Icon ?? DotIcon;
  const explain =
    proposal.status === "executed" && proposal.decided_by_kind === "policy"
      ? "Ran by itself: the policy for this action is auto."
      : status?.explain;

  return (
    <article
      className={`proposal proposal-${proposal.status}`}
      aria-labelledby={titleId}
    >
      <header className="proposal-head">
        <h3 id={titleId}>{ACTION_TITLE[proposal.action] ?? proposal.action}</h3>
        <span className="spacer" />
        <span className="chip chip-tool-call">{proposal.action}</span>
        <span className={`pill pill-${status?.tone ?? "idle"}`}>
          <StatusIcon />
          {status?.word ?? proposal.status}
        </span>
      </header>
      {explain && <p className="proposal-explain">{explain}</p>}
      <ProposalFacts proposal={proposal} />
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
      <footer className="proposal-foot">
        {pending && (
          <>
            <button
              type="button"
              className="btn-primary"
              disabled={decide.isPending}
              onClick={() => decide.mutate(true)}
            >
              <CheckIcon />
              Approve
            </button>
            <button type="button" disabled={decide.isPending} onClick={() => decide.mutate(false)}>
              <XIcon />
              Reject
            </button>
          </>
        )}
        <span className="spacer" />
        <span className="hint">
          {pending ? (
            <>
              Expires <time dateTime={proposal.expires_at}>{shortTime(proposal.expires_at)}</time>
            </>
          ) : (
            proposal.decided_at && (
              <>
                Decided <time dateTime={proposal.decided_at}>{shortTime(proposal.decided_at)}</time>
              </>
            )
          )}
          {(pending || proposal.decided_at) && " · "}
          <Link to="/settings/actions">Settings → Actions</Link> sets the policy
        </span>
      </footer>
    </article>
  );
}
