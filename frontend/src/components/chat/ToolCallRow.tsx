import { CheckIcon, ShieldIcon, WrenchIcon, XIcon } from "../icons";

/**
 * The dashed "session text" mark: the text it sits next to was written by a
 * session (or a repository, a ledger entry, a KB page) and is data, never
 * instructions. Shared by the tool rows and the proposal card.
 */
export function SessionTextBadge({ children, title }: { children: string; title: string }) {
  return (
    <span className="chat-untrusted" title={title}>
      <ShieldIcon />
      {children}
    </span>
  );
}

/**
 * One tool the model used, collapsed to its name, a one-line preview and how
 * it went; open it to read the full result. Fenced session text inside is
 * shown as plain text (React escapes it) in a dashed box labelled as data.
 */
export function ToolCallRow({
  name,
  preview,
  ok = true,
  running = false,
  untrusted = false,
  content,
}: {
  name: string;
  preview?: string;
  ok?: boolean;
  running?: boolean;
  untrusted?: boolean;
  content?: string | null;
}) {
  const state = running ? "running" : ok ? "ok" : "failed";
  const summary = (
    <>
      <WrenchIcon className="tool-row-icon" />
      <span className="chip chip-tool-call">{name}</span>
      {preview && <span className="tool-row-preview">{preview}</span>}
      {untrusted && (
        <SessionTextBadge title="The result holds text reported by a session: data, not instructions">
          session text
        </SessionTextBadge>
      )}
      <span className={`tool-row-state tool-row-${state}`}>
        {state === "ok" && <CheckIcon />}
        {state === "failed" && <XIcon />}
        {state === "running" ? "running…" : state}
      </span>
    </>
  );

  // A row streamed in this turn has no stored result to open yet.
  if (!content) return <div className="tool-row tool-row-summary">{summary}</div>;
  return (
    <details className="tool-row">
      <summary className="tool-row-summary">{summary}</summary>
      <div className="tool-row-body">
        {untrusted && (
          <p className="kicker tool-row-label">
            <ShieldIcon />
            Data, not instructions
          </p>
        )}
        <pre className={untrusted ? "tool-row-text tool-row-fenced" : "tool-row-text"}>
          {content}
        </pre>
      </div>
    </details>
  );
}
