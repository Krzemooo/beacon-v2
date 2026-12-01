import type { SessionStatus } from "../../api/client";
import { MESSAGE_LIMIT, describeEvent } from "../../eventText";
import { describeMessage } from "../../sessions";
import { EventContent } from "./EventContent";
import { KindChip } from "./EventParts";

/**
 * A session's last message in full: cleaned and formatted (a command, a
 * path, markdown with real tables), with the text exactly as it was
 * reported one click away. `hook` is the hook that produced it, when the page
 * knows (the newest event); without it the kind is guessed from the status.
 */
export function LastMessage({
  status,
  message,
  hook,
  cwd,
}: {
  status: SessionStatus;
  message: string | null;
  hook: string | null;
  cwd: string | null;
}) {
  if (!message?.trim()) return <p className="meta">No message yet</p>;
  const description = describeEvent({ hook_event_name: hook, status, message }, { cwd });
  const { verb } = describeMessage(status, message);
  return (
    <div className="last-message">
      <div className="last-lead">
        <KindChip description={description} />
        {verb && <span className={`msg-verb verb-${status}`}>{verb}</span>}
      </div>
      <EventContent description={description} clamp={false} />
      {description.truncated && <p className="hint last-cut">Cut to {MESSAGE_LIMIT} characters.</p>}
      <details className="raw-text">
        <summary>Show raw text</summary>
        <pre>{message}</pre>
      </details>
    </div>
  );
}
