import type { ComponentType } from "react";
import type { SessionStatus } from "../../api/client";
import { describeMessage } from "../../sessions";
import { FileIcon, PencilIcon, TerminalIcon, WrenchIcon } from "../icons";

// One icon per tool family; any other tool (Grep, WebFetch, an MCP tool...)
// gets the wrench. The tool's name is always written next to it.
const TOOL_ICONS: Record<string, ComponentType> = {
  Bash: TerminalIcon,
  Read: FileIcon,
  Edit: PencilIcon,
  MultiEdit: PencilIcon,
  Write: PencilIcon,
  NotebookEdit: PencilIcon,
};

/** The tool a message is about: its icon and name in a small mono label. */
export function ToolTag({ name }: { name: string }) {
  const Icon = TOOL_ICONS[name] ?? WrenchIcon;
  return (
    <span className="chip chip-tool-call">
      <Icon />
      {name}
    </span>
  );
}

/**
 * A session's last message, as the design shows it: a tool chip (or a kicker
 * such as NOTICE / FINISHED / ENDED) in front, then the text.
 *
 * The text was reported by the session: it is shown as plain text (React
 * escapes it), clipped to two lines, with the whole message in the tooltip.
 */
export function MessageLine({
  status,
  message,
}: {
  status: SessionStatus;
  message: string | null;
}) {
  const parts = describeMessage(status, message);
  const hasText = parts.text !== "" || parts.verb !== null;
  return (
    <p className="msg" title={message ?? undefined}>
      <span className="msg-lead">
        {parts.tool && <ToolTag name={parts.tool} />}
        {parts.kicker && <span className="kicker">{parts.kicker}</span>}
      </span>
      {hasText ? (
        <span className={parts.mono ? "msg-text mono" : "msg-text"}>
          {parts.verb && <span className={`msg-verb verb-${status}`}>{parts.verb} </span>}
          {parts.quote ? `\u201c${parts.text}\u201d` : parts.text}
        </span>
      ) : (
        !parts.tool && <span className="msg-text meta">No message yet</span>
      )}
    </p>
  );
}
