import type { Assignment, SessionSummary } from "../../api/client";
import { countdown, leaseFraction, shortId } from "../../tasks";
import { CopyButton } from "../CopyButton";
import { StatusPill } from "../StatusPill";

// Under this many seconds the box says "N:NN left" instead of "ends in N:NN".
const LOW_SECONDS = 300;

/**
 * The lease a session holds on a task: when it runs out if the session says
 * nothing (every event it sends pushes the expiry on), the session, its
 * machine, and whether the brief has reached it.
 *
 * `now` comes from the board's one clock, so every box ticks together.
 */
export function LeaseBox({
  lease,
  session,
  now,
}: {
  lease: Assignment;
  session: SessionSummary | undefined;
  now: number;
}) {
  const expiresAt = lease.lease_expires_at;
  const secondsLeft = expiresAt === null ? null : (Date.parse(expiresAt) - now) / 1000;
  const fraction = leaseFraction(lease, session?.last_event_received_at, now);

  return (
    <div className="lease" role="group" aria-label="Lease">
      <div className="lease-head">
        <span className="kicker">Lease</span>
        {expiresAt !== null && secondsLeft !== null && (
          <span className="lease-ends">
            {secondsLeft <= 0 ? (
              <strong>expired</strong>
            ) : secondsLeft < LOW_SECONDS ? (
              <>
                <strong>{countdown(expiresAt, now)}</strong> left if quiet
              </>
            ) : (
              <>
                ends in <strong>{countdown(expiresAt, now)}</strong> if quiet
              </>
            )}
          </span>
        )}
      </div>
      {fraction !== null && (
        // The words above say the same thing; the bar is only a glance.
        <span className="meter" aria-hidden="true">
          <span style={{ width: `${Math.round(fraction * 100)}%` }} />
        </span>
      )}
      <div className="lease-session">
        {/* The session's own status, apart from the task's: the two never merge. */}
        {session ? <StatusPill status={session.status} /> : <span className="chip chip-stale">unknown</span>}
        {session?.stale && <span className="chip chip-stale">stale</span>}
        <span className="mono" title={lease.session_id}>
          {shortId(lease.session_id)}
        </span>
        <CopyButton value={lease.session_id} what="session ID" />
        <span className="spacer" />
        <span className="lease-machine">{lease.machine}</span>
      </div>
      {lease.brief_pending && (
        <p className="hint">Brief pending: it reaches the session at its next Stop.</p>
      )}
    </div>
  );
}
