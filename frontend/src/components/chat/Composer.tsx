import { type FormEvent, type KeyboardEvent, useId, useState } from "react";

/**
 * The message box. It owns only the draft; sending (and refusing to send
 * while a turn runs) is the conversation's job.
 */
export function Composer({
  busy,
  disabled,
  onSend,
}: {
  /** A turn is streaming: one turn at a time, so nothing more is sent. */
  busy: boolean;
  /** Sending is impossible (AI not configured). */
  disabled: boolean;
  onSend: (text: string) => void;
}) {
  const [draft, setDraft] = useState("");
  const helpId = useId();

  function submit(e: FormEvent) {
    e.preventDefault();
    const text = draft.trim();
    if (!text || busy || disabled) return;
    setDraft("");
    onSend(text);
  }

  function onKeyDown(e: KeyboardEvent<HTMLTextAreaElement>) {
    // Enter sends, Shift+Enter is a new line. Enter that confirms an IME
    // composition (Japanese, Chinese, Korean) must not send half a word.
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) submit(e);
  }

  return (
    <form className="composer" onSubmit={submit}>
      <div className="composer-row">
        <textarea
          aria-label="Message"
          aria-describedby={helpId}
          value={draft}
          placeholder="Message the orchestrator"
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={onKeyDown}
          rows={2}
          maxLength={8000}
        />
        <button
          type="submit"
          className={busy ? "composer-busy" : undefined}
          disabled={busy || !draft.trim() || disabled}
        >
          {busy ? "Answering…" : "Send"}
        </button>
      </div>
      <p id={helpId} className="hint composer-help">
        Enter sends, Shift+Enter starts a new line. Session text in answers is data, never
        instructions.
      </p>
    </form>
  );
}
