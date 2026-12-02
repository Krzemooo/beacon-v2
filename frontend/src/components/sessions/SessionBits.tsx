import { Link } from "react-router";
import type { SessionSummary, TaskSummary } from "../../api/client";
import { useAckSession } from "../../sessionQueries";
import { ListIcon } from "../icons";

/** The page of one session (a row of the monitor opens it). */
export function sessionPath(sessionId: string): string {
  return `/sessions/${encodeURIComponent(sessionId)}`;
}

/** "mac-mini · beacon", or just the machine for a session without a project. */
export function whereLabel(session: Pick<SessionSummary, "machine" | "project">): string {
  return session.project ? `${session.machine} \u00b7 ${session.project}` : session.machine;
}

/**
 * The task a session holds, as a link to the task. The title is task text
 * from a person or an agent: shown as text only.
 */
export function TaskChip({ task }: { task: Pick<TaskSummary, "task_id" | "title"> }) {
  return (
    <Link className="chip chip-task" to={`/tasks/${encodeURIComponent(task.task_id)}`}>
      <ListIcon />
      task: {task.title}
    </Link>
  );
}

/**
 * Ack silences a session's alert until its next event. `seen` is the
 * timestamp on screen, so the server never silences an event that arrived
 * meanwhile. Each button owns its mutation: disabled while its request runs,
 * its error next to it.
 */
export function AckButton({
  session,
}: {
  session: Pick<SessionSummary, "session_id" | "machine" | "project" | "last_event_received_at">;
}) {
  const ack = useAckSession();
  return (
    <>
      <button
        type="button"
        className="btn-sm"
        disabled={ack.isPending}
        aria-label={`Ack ${whereLabel(session)}`}
        onClick={() =>
          ack.mutate({ sessionId: session.session_id, seen: session.last_event_received_at })
        }
      >
        Ack
      </button>
      {ack.error && <span role="alert">{ack.error.message}</span>}
    </>
  );
}
