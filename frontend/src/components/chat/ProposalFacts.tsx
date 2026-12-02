import type { Proposal } from "../../api/chat";
import { shortId } from "../../chat";
import { useSessions } from "../../queries";
import { useTask } from "../../tasks";
import { StatusPill } from "../StatusPill";
import { TaskStatusChip } from "../TaskStatusChip";
import { LockIcon } from "../icons";
import { SessionTextBadge } from "./ToolCallRow";

// Payload fields shown in their own row (TASK, SESSION) rather than as raw ones.
const SHOWN_AS_ROWS: readonly string[] = ["task_id", "create_proposal_id", "title", "session_id"];

const POLICY_HINT: Record<string, string> = {
  confirm: "Waits for your Approve or Reject.",
  auto: "Runs by itself, unless the turn read session text.",
  deny: "Refused at once.",
};

/**
 * What a proposal would touch: the task and the session it names, looked up
 * so you read titles and machines rather than ids, the policy it runs
 * under, and every other payload field as plain text.
 *
 * The payload is written by the model, so every value is rendered as text
 * (React escapes it) and an id that matches nothing is shown as it is.
 */
export function ProposalFacts({ proposal }: { proposal: Proposal }) {
  const { payload } = proposal;
  const taskId = typeof payload.task_id === "string" ? payload.task_id : null;
  const newTitle = typeof payload.title === "string" ? payload.title : null;
  const sessionId = typeof payload.session_id === "string" ? payload.session_id : null;
  const fromProposal = typeof payload.create_proposal_id === "string";
  const rest = Object.entries(payload).filter(
    ([key, value]) => !SHOWN_AS_ROWS.includes(key) && value !== null && value !== "",
  );

  return (
    <dl className="facts proposal-facts">
      {(taskId || newTitle || fromProposal) && (
        <div>
          <dt>Task</dt>
          <dd>
            {taskId ? (
              <TaskFact taskId={taskId} />
            ) : newTitle ? (
              <>
                {newTitle} <span className="hint">new task</span>
              </>
            ) : (
              "the task the create_task proposal above makes"
            )}
          </dd>
        </div>
      )}
      {sessionId && (
        <div>
          <dt>Session</dt>
          <dd>
            <SessionFact sessionId={sessionId} />
          </dd>
        </div>
      )}
      <div>
        <dt>Policy</dt>
        <dd>
          <span className="chip proposal-policy" title={POLICY_HINT[proposal.policy]}>
            <LockIcon />
            {proposal.policy}
          </span>
          {proposal.read_untrusted && (
            <SessionTextBadge
              title={
                "This turn read text reported by sessions. Such text can try to steer the " +
                "model, so nothing it proposes runs without your click, whatever the policy."
              }
            >
              this turn read session text
            </SessionTextBadge>
          )}
        </dd>
      </div>
      {rest.map(([key, value]) => (
        <div key={key}>
          <dt>{key.replace(/_/g, " ")}</dt>
          {/* Plain text: React escapes it, so a payload cannot inject markup. */}
          <dd>{typeof value === "string" ? value : JSON.stringify(value)}</dd>
        </div>
      ))}
    </dl>
  );
}

function TaskFact({ taskId }: { taskId: string }) {
  const task = useTask(taskId).data;
  if (!task) return <span title={taskId}>{shortId(taskId)}</span>;
  return (
    <>
      {task.title} <TaskStatusChip status={task.status} />
    </>
  );
}

function SessionFact({ sessionId }: { sessionId: string }) {
  const session = useSessions().data?.find((s) => s.session_id === sessionId);
  const id = <span title={sessionId}>{shortId(sessionId)}</span>;
  if (!session) return id;
  return (
    <>
      {id} · {session.machine}
      {session.project && ` · ${session.project}`} <StatusPill status={session.status} />
    </>
  );
}
