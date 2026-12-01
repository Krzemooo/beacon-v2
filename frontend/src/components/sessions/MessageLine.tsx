import type { SessionStatus } from "../../api/client";
import { CUT_MARK, describeEvent } from "../../eventText";
import { describeMessage } from "../../sessions";
import { KindChip, PathText } from "./EventParts";

/**
 * A session's last message, as the design shows it: a tool chip (or a kicker
 * such as NOTICE / FINISHED / ENDED) in front, then the text.
 *
 * The text was reported by the session: it is cleaned (`describeEvent`: the
 * `cd` into the session's directory and `set -e` lines are dropped from a
 * command, a path is split, markdown is flattened) and shown as plain text
 * (React escapes it), clipped to two lines, with the whole original message
 * in the tooltip. `cwd` is the session's directory, when the caller knows it.
 */
export function MessageLine({
  status,
  message,
  cwd = null,
}: {
  status: SessionStatus;
  message: string | null;
  cwd?: string | null;
}) {
  const parts = describeMessage(status, message);
  // No hook name here (the list gives only the text), so the kind is guessed from the text and status.
  const description = describeEvent({ hook_event_name: null, status, message }, { cwd });
  // `describeEvent` takes the cut mark off the text; the monitor puts it back as the last character.
  const mark = description.truncated ? CUT_MARK : "";
  const text = message?.trim() ? description.summary : parts.text;
  const hasText = text !== "" || parts.verb !== null;
  return (
    <p className="msg" title={message ?? undefined}>
      <span className="msg-lead">
        {parts.tool && <KindChip description={description} />}
        {parts.kicker && <span className="kicker">{parts.kicker}</span>}
      </span>
      {hasText ? (
        <span className={description.mono ? "msg-text mono" : "msg-text"}>
          {parts.verb && <span className={`msg-verb verb-${status}`}>{parts.verb} </span>}
          {description.where && <span className="meta">in {description.where} </span>}
          {description.path ? (
            <PathText path={description.path} />
          ) : parts.quote ? (
            `\u201c${text}${mark}\u201d`
          ) : (
            text + mark
          )}
        </span>
      ) : (
        !parts.tool && <span className="msg-text meta">No message yet</span>
      )}
    </p>
  );
}
