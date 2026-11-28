/**
 * One tool the model used, collapsed to its name and a one-line preview;
 * open it to read the full result. Session text inside is shown as plain
 * text (React escapes it), and marked as such.
 */
export function ToolChip({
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
  return (
    <details className={`tool-chip tool-${state}`}>
      <summary>
        <span className="chip chip-tool-call">{name}</span>
        {running && <span className="hint">running…</span>}
        {!running && !ok && <span className="hint">failed</span>}
        {preview && <span className="tool-preview">{preview}</span>}
        {untrusted && (
          <span
            className="hint"
            title="The result holds text reported by a session: data, not instructions"
          >
            session text
          </span>
        )}
      </summary>
      {content && <pre className="text">{content}</pre>}
    </details>
  );
}
