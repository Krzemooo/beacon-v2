import type { SessionSummary } from "../../api/client";
import { CUT_MARK, describeEvent } from "../../eventText";
import { describeMessage, shownMessage } from "../../sessions";
import { KindChip, PathText } from "./EventParts";

/**
 * A session's message line, as the design shows it. By default it is the
 * session's newest prompt or final answer, with PROMPT or FINISHED in front
 * (`shownMessage` says which text; tool calls never show here). A session
 * that waits or failed shows its current message instead, with a tool chip
 * or a kicker such as NOTICE / FAILED in front: that is why it needs you.
 *
 * The text was reported by the session: it is cleaned (`describeEvent`: the
 * `cd` into the session's directory and `set -e` lines are dropped from a
 * command, a path is split, markdown is flattened) and shown as plain text
 * (React escapes it), clipped to two lines, with the whole original message
 * in the tooltip. The session's directory is taken from `session.cwd`.
 */
export function MessageLine({
  session,
}: {
  session: Pick<
    SessionSummary,
    "status" | "cwd" | "last_message" | "last_turn_kind" | "last_turn_message"
  >;
}) {
  const shown = shownMessage(session);
  return shown.source === "turn" ? (
    <TurnLine turn={shown.turn} message={shown.message} cwd={session.cwd} />
  ) : (
    <CurrentLine
      status={session.status}
      message={shown.source === "current" ? shown.message : null}
      cwd={session.cwd}
    />
  );
}

/** The newest prompt or answer: a kicker and the text in quotes. */
function TurnLine({
  turn,
  message,
  cwd,
}: {
  turn: "prompt" | "finished";
  message: string;
  cwd: string | null;
}) {
  // The hook is known here, so a prompt that starts "Bash: ..." is not taken for a tool call.
  const description = describeEvent(
    { hook_event_name: turn === "prompt" ? "UserPromptSubmit" : "Stop", status: "idle", message },
    { cwd },
  );
  // `describeEvent` takes the cut mark off the text; the monitor puts it back as the last character.
  const mark = description.truncated ? CUT_MARK : "";
  return (
    <p className="msg" title={message}>
      <span className="msg-lead">
        <span className="kicker">{description.label}</span>
      </span>
      {description.summary ? (
        <span className="msg-text">{`\u201c${description.summary}${mark}\u201d`}</span>
      ) : (
        <span className="msg-text meta">No message yet</span>
      )}
    </p>
  );
}

/** The current message (a session that waits or failed): a tool call or free text. */
function CurrentLine({
  status,
  message,
  cwd,
}: {
  status: SessionSummary["status"];
  message: string | null;
  cwd: string | null;
}) {
  const parts = describeMessage(status, message);
  // No hook name here (the list gives only the text), so the kind is guessed from the text and status.
  const description = describeEvent({ hook_event_name: null, status, message }, { cwd });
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
          {description.path ? <PathText path={description.path} /> : text + mark}
        </span>
      ) : (
        !parts.tool && <span className="msg-text meta">No message yet</span>
      )}
    </p>
  );
}
