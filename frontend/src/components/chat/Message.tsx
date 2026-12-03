import { type ReactNode, useMemo } from "react";
import type { ChatMessage } from "../../api/chat";
import { shortTime, toolFailed, toolPreview } from "../../chat";
import { parseMarkdown } from "../../eventText";
import { Markdown } from "../Markdown";
import { DotIcon, SparkleIcon } from "../icons";
import { ToolCallRow } from "./ToolCallRow";

/**
 * The model's answer as formatted Markdown. The model writes Markdown, and
 * what it writes may echo untrusted session text, so it goes through the same
 * text-only parser as every other reported text: no HTML, no links. `tail` is
 * the streaming cursor, which stays at the end of the last block while the
 * answer grows (an unfinished fence or table is read as far as it goes).
 */
export function ChatMarkdown({ text, tail }: { text: string; tail?: ReactNode }) {
  const blocks = useMemo(() => parseMarkdown(text, { headings: true }), [text]);
  return <Markdown blocks={blocks} tail={tail} />;
}

/**
 * An answer of the orchestrator: the avatar mark, "Orchestrator · model ·
 * time", and the text. While a turn runs the same shell shows the streamed
 * text with a `streaming` pill and a cursor block at its end.
 */
export function OrchestratorMessage({
  model,
  at,
  state,
  streaming = false,
  children,
}: {
  model: string | null;
  at?: string;
  state?: string;
  streaming?: boolean;
  children: ReactNode;
}) {
  return (
    // aria-busy while streaming: a screen reader waits for the finished
    // answer instead of re-reading the message on every new word.
    <div className="msg-orchestrator" aria-busy={streaming || undefined}>
      <span className="msg-avatar">
        <SparkleIcon />
      </span>
      <div className="msg-main">
        <p className="msg-head">
          <span>Orchestrator</span>
          {/* ADR-033: every answer says which model wrote it. */}
          {model && (
            <>
              <span aria-hidden="true">·</span>
              <span>{model}</span>
            </>
          )}
          {at && (
            <>
              <span aria-hidden="true">·</span>
              <time dateTime={at}>{shortTime(at)}</time>
            </>
          )}
          {streaming && (
            <span className="pill pill-working">
              <DotIcon />
              streaming
            </span>
          )}
          {state && state !== "complete" && <span className="chip chip-stale">{state}</span>}
        </p>
        <div className="msg-body">{children}</div>
      </div>
    </div>
  );
}

/** One stored message of a conversation, by its role. */
export function StoredMessage({ message }: { message: ChatMessage }) {
  if (message.role === "tool") {
    return (
      <ToolCallRow
        name={message.tool_name ?? "tool"}
        preview={toolPreview(message.content)}
        ok={!toolFailed(message.content)}
        untrusted={message.untrusted}
        content={message.content}
      />
    );
  }
  if (message.role === "action_result") {
    return <p className="chat-notice">{message.content}</p>;
  }
  if (message.role === "assistant" && !message.content) {
    // Only tool calls; their results show as rows.
    if (message.state === "complete") return null;
    return <p className="hint chat-notice">(no answer: {message.state})</p>;
  }
  if (message.role === "user") {
    return (
      <div className="msg-user">
        <span className="visually-hidden">You:</span>
        <div className="msg-body">{message.content}</div>
      </div>
    );
  }
  return (
    <OrchestratorMessage model={message.model} at={message.created_at} state={message.state}>
      <ChatMarkdown text={message.content ?? ""} />
    </OrchestratorMessage>
  );
}
