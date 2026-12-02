import { Link } from "react-router";
import type { SessionSummary, TaskSummary } from "../../api/client";
import { useLedgerHealth } from "../../ledger";
import { ago, needsYou } from "../../sessions";
import { CheckSquareIcon } from "../icons";
import { StatusPill } from "../StatusPill";
import { MessageLine } from "./MessageLine";
import { AckButton, TaskChip, sessionPath, whereLabel } from "./SessionBits";

/**
 * Sessions that wait, fail or finish and have not been acknowledged, the
 * longest wait first, so the one you have kept waiting longest is on top.
 */
export function NeedsYouCard({
  sessions,
  tasks,
  now,
}: {
  sessions: SessionSummary[];
  /** session_id -> the task it holds. */
  tasks: Map<string, TaskSummary>;
  now: number;
}) {
  const waiting = needsYou(sessions);
  // The server's count of the review queue, the number the Review page lists.
  const proposals = useLedgerHealth().data?.pending_reviews ?? 0;
  return (
    <section className="card board-card needs-card" aria-labelledby="needs-title">
      <div className="card-header board-head">
        <div>
          <h2 id="needs-title" className="card-title">
            Needs you
          </h2>
          <p className="meta">Waiting, error or done, not acknowledged · longest wait first</p>
        </div>
        <span className="spacer" />
        <span className="count">{waiting.length}</span>
      </div>
      {waiting.length === 0 ? (
        <p className="empty">
          Nothing needs you. A session that waits, fails or finishes shows up here until you Ack it.
        </p>
      ) : (
        <ul className="needs-list">
          {waiting.map((s) => {
            const task = tasks.get(s.session_id);
            return (
              <li key={s.session_id} className={`needs-item st-${s.status}`}>
                <div className="needs-top">
                  <StatusPill status={s.status} />
                  <Link className="needs-where" to={sessionPath(s.session_id)}>
                    {whereLabel(s)}
                  </Link>
                  <time className="seen mono" dateTime={s.last_event_received_at}>
                    {ago(s.last_event_received_at, now)}
                  </time>
                </div>
                <MessageLine status={s.status} message={s.last_message} cwd={s.cwd} />
                <div className="needs-actions">
                  <AckButton session={s} />
                  {task && <TaskChip task={task} />}
                </div>
              </li>
            );
          })}
        </ul>
      )}
      {proposals > 0 && (
        <div className="card-footer">
          <CheckSquareIcon />
          <span>
            {proposals} ledger {proposals === 1 ? "proposal waits" : "proposals wait"}
          </span>
          <span className="spacer" />
          <Link className="link-accent" to="/review">
            Review
          </Link>
        </div>
      )}
    </section>
  );
}
