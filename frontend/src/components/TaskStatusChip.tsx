import type { TaskStatus } from "../api/client";
import { statusLabel } from "../tasks";

/** A task's status: chosen, "how the work is going". Never merged with the
 * session's own status, which StatusChip shows next to it. */
export function TaskStatusChip({ status }: { status: TaskStatus }) {
  return (
    <span className={`chip task-chip task-${status}`} title="task status">
      {statusLabel(status)}
    </span>
  );
}
