import type { SessionDetail } from "../../api/client";
import { describeEvent, type EventDescription } from "../../eventText";
import { describeMessage, shownMessage } from "../../sessions";
import { RawText } from "../Markdown";
import { EventContent } from "./EventContent";
import { KindChip } from "./EventParts";

/**
 * A session's last message in full: cleaned and formatted (a command, a
 * path, markdown with real tables), with the text exactly as it was
 * reported one click away.
 *
 * Which text is the same rule as the monitor (`shownMessage`): the newest
 * prompt or final answer, with a small PROMPT / FINISHED kicker; a session
 * that waits or failed shows its current message. Unlike the monitor, a
 * session with no turn yet falls back to its current message, so a brand-new
 * session shows something. `hook` is the hook that produced the current
 * message, when the page knows (the newest event); without it the kind is
 * guessed from the status.
 */
export function LastMessage({
  session,
  hook,
}: {
  session: Pick<
    SessionDetail,
    "status" | "cwd" | "last_message" | "last_turn_kind" | "last_turn_message"
  >;
  hook: string | null;
}) {
  const { status, cwd } = session;
  const shown = shownMessage(session, { fallbackToCurrent: true });
  if (shown.source === "turn") {
    // The kind of a turn is known, so the hook is too.
    const description = describeEvent(
      {
        hook_event_name: shown.turn === "prompt" ? "UserPromptSubmit" : "Stop",
        status,
        message: shown.message,
      },
      { cwd },
    );
    return (
      <div className={`last-message msg-kind-${description.kind}`}>
        <span className="kicker">{description.label}</span>
        <Body description={description} message={shown.message} />
      </div>
    );
  }

  // `shownMessage` with a fallback is never "none"; the check narrows the type.
  const message = shown.source === "current" ? shown.message : null;
  if (!message?.trim()) return <p className="meta">No message yet</p>;
  const description = describeEvent({ hook_event_name: hook, status, message }, { cwd });
  const { verb } = describeMessage(status, message);
  return (
    <div className={`last-message msg-kind-${description.kind}`}>
      <div className="last-lead">
        <KindChip description={description} />
        {verb && <span className={`msg-verb verb-${status}`}>{verb}</span>}
      </div>
      <Body description={description} message={message} />
    </div>
  );
}

function Body({
  description,
  message,
}: {
  description: EventDescription;
  message: string;
}) {
  return (
    <>
      <EventContent description={description} clamp={false} />
      {description.truncated && <p className="hint last-cut">Cut by the reporter.</p>}
      <RawText text={message} />
    </>
  );
}
