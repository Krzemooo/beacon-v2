import { type FormEvent, type KeyboardEvent, type ReactNode, useId, useRef, useState } from "react";
import type { MessageStatus, SessionMessage, SessionStatus } from "../../api/client";
import { ago } from "../../sessions";
import {
  MAX_REPLY_CHARS,
  REMAINING_SHOWN_AT,
  deliveryHint,
  isLongReply,
  replyLength,
  useCancelSessionMessage,
  useSendSessionMessage,
  useSessionMessages,
} from "../../sessionMessages";
import { useNow } from "../../tasks";
import { CheckIcon, ClockIcon, RingIcon, XIcon } from "../icons";

/**
 * Reply to a session from the panel, and see what happened to the replies
 * already sent. A reply cannot be typed into a terminal: it waits and rides on
 * the session's next hook, so the card says so instead of promising an instant
 * answer. `status` (when the page knows it) only changes the wording; `context`
 * is a line saying which session this is, for a page that is not the session's own.
 */
export function ReplyCard({
  sessionId,
  status,
  context,
}: {
  sessionId: string;
  status?: SessionStatus;
  context?: ReactNode;
}) {
  const headingId = useId();
  return (
    <section className="card board-card reply-card" aria-labelledby={headingId}>
      <div className="card-header board-head">
        <h3 className="card-title" id={headingId}>
          Reply to this session
        </h3>
      </div>
      <div className="session-body reply-body">
        {context && <p className="hint">{context}</p>}
        <ReplyForm sessionId={sessionId} status={status} />
        <ReplyList sessionId={sessionId} />
      </div>
    </section>
  );
}

function ReplyForm({ sessionId, status }: { sessionId: string; status?: SessionStatus }) {
  const send = useSendSessionMessage(sessionId);
  const [draft, setDraft] = useState("");
  const [sent, setSent] = useState(false);
  const textarea = useRef<HTMLTextAreaElement>(null);
  const textId = useId();
  const hintId = useId();
  const countId = useId();

  const text = draft.trim();
  const remaining = MAX_REPLY_CHARS - replyLength(text);
  const over = remaining < 0;
  const canSend = text !== "" && !over && !send.isPending;

  function submit(event?: FormEvent) {
    event?.preventDefault();
    if (!canSend) return;
    send.mutate(text, {
      onSuccess: () => {
        // Keep what was typed meanwhile; clear only the text that was sent.
        setDraft((current) => (current.trim() === text ? "" : current));
        setSent(true);
        // A click on Send leaves focus on a button that is now disabled
        // (the draft is empty), which would drop it to the page: put it back.
        textarea.current?.focus();
      },
    });
  }

  function onKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    // Plain Enter is a new line (a reply can be several paragraphs); Ctrl or
    // Cmd with it sends. Enter that confirms an IME composition is left alone.
    if (event.key === "Enter" && (event.ctrlKey || event.metaKey) && !event.nativeEvent.isComposing) {
      submit();
    }
  }

  return (
    <form className="reply-form" onSubmit={submit}>
      <label htmlFor={textId}>Your reply</label>
      <textarea
        id={textId}
        ref={textarea}
        rows={3}
        value={draft}
        aria-describedby={`${hintId} ${countId}`}
        aria-invalid={over || undefined}
        onChange={(event) => {
          setDraft(event.target.value);
          setSent(false);
          // A refusal is about the text that was sent: editing it clears the message.
          if (send.isError) send.reset();
        }}
        onKeyDown={onKeyDown}
      />
      <p id={hintId} className="hint">
        {deliveryHint(status)} A reply that has not arrived after about an hour expires.
      </p>
      <div className="reply-actions">
        <button type="submit" className="btn-primary" disabled={!canSend}>
          Send reply
        </button>
        <span className="hint">Ctrl or Cmd + Enter sends.</span>
        <span id={countId} className={over ? "field-error reply-count" : "hint reply-count"}>
          {over
            ? `${characters(-remaining)} over the ${MAX_REPLY_CHARS} limit`
            : remaining <= REMAINING_SHOWN_AT
              ? `${characters(remaining)} left`
              : null}
        </span>
      </div>
      {send.error && <p role="alert">{send.error.message}</p>}
      {/* Always in the page, so the screen reader announces the text when it appears. */}
      <p role="status" className="hint reply-note">
        {sent ? "Reply queued. It waits for the session's next hook." : ""}
      </p>
    </form>
  );
}

function ReplyList({ sessionId }: { sessionId: string }) {
  const query = useSessionMessages(sessionId);
  const now = useNow(10_000);
  const headingId = useId();

  let body;
  if (query.error) {
    body = <p role="alert">{query.error.message}</p>;
  } else if (!query.data) {
    body = <p className="empty">Loading replies…</p>;
  } else if (query.data.length === 0) {
    body = <p className="empty">No replies sent to this session yet.</p>;
  } else {
    body = (
      <ul className="reply-list" aria-labelledby={headingId}>
        {query.data.map((message) => (
          <ReplyItem key={message.message_id} message={message} now={now} />
        ))}
      </ul>
    );
  }
  return (
    <div className="reply-sent">
      <h4 className="kicker" id={headingId}>
        Replies sent
      </h4>
      {body}
    </div>
  );
}

// One icon per status next to the word, so the chip reads without its colour.
const CHIPS: Record<MessageStatus, { icon: typeof CheckIcon; tone: string }> = {
  pending: { icon: ClockIcon, tone: "pill-working" },
  delivered: { icon: CheckIcon, tone: "pill-done" },
  expired: { icon: RingIcon, tone: "pill-waiting" },
  cancelled: { icon: XIcon, tone: "pill-idle" },
};

function ReplyItem({ message, now }: { message: SessionMessage; now: number }) {
  const item = useRef<HTMLLIElement>(null);
  const { icon: Icon, tone } = CHIPS[message.status];
  return (
    // tabIndex -1: not in the tab order, but focus can be sent here after a
    // cancel, when the button that had it is gone.
    <li className="reply-item" ref={item} tabIndex={-1}>
      <div className="reply-head">
        <span className={`pill ${tone}`}>
          <Icon />
          {message.status}
        </span>
        <span className="meta">
          sent <time dateTime={message.created_at}>{ago(message.created_at, now)} ago</time>
          {message.status === "delivered" && message.delivered_at && (
            <>
              {" "}
              · delivered <time dateTime={message.delivered_at}>{ago(message.delivered_at, now)} ago</time>
            </>
          )}
          {message.status === "pending" && " · waiting for the session"}
          {message.status === "expired" && " · it never reached the session"}
          {message.status === "cancelled" && " · you took it back before it arrived"}
        </span>
        {message.status === "pending" && (
          <CancelButton message={message} onCancelled={() => item.current?.focus()} />
        )}
      </div>
      <ReplyText text={message.text} />
    </li>
  );
}

function CancelButton({
  message,
  onCancelled,
}: {
  message: SessionMessage;
  onCancelled: () => void;
}) {
  const cancel = useCancelSessionMessage(message.session_id, onCancelled);
  return (
    <>
      <button
        type="button"
        className="btn-sm reply-cancel"
        disabled={cancel.isPending}
        aria-label={`Cancel reply: ${preview(message.text)}`}
        onClick={() => cancel.mutate(message.message_id)}
      >
        <XIcon />
        Cancel
      </button>
      {cancel.error && <span role="alert">{cancel.error.message}</span>}
    </>
  );
}

/** The start of a reply, enough to tell replies apart in a button's name. */
function preview(text: string): string {
  const flat = text.replace(/\s+/g, " ").trim();
  return flat.length > 40 ? `${flat.slice(0, 40)}…` : flat;
}

/** The reply as plain text (it is the operator's own, never markup), cut short until asked for. */
function ReplyText({ text }: { text: string }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  const long = isLongReply(text);
  return (
    <>
      <p id={id} className={long && !open ? "reply-text reply-text-clamped" : "reply-text"}>
        {text}
      </p>
      {long && (
        <button
          type="button"
          className="btn-link btn-sm"
          aria-expanded={open}
          aria-controls={id}
          onClick={() => setOpen(!open)}
        >
          {open ? "Show less" : "Show more"}
        </button>
      )}
    </>
  );
}

function characters(count: number): string {
  return `${count} character${count === 1 ? "" : "s"}`;
}
