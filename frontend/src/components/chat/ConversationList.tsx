import { useId } from "react";
import { Link } from "react-router";
import { listAge, useConversations } from "../../chat";
import { PlusIcon } from "../icons";

/** The left column of the chat: every conversation, newest first, and New. */
export function ConversationList({ current }: { current: string | undefined }) {
  const list = useConversations();
  const headingId = useId();
  const now = new Date();

  return (
    <aside className="chat-list" aria-labelledby={headingId}>
      <div className="chat-list-head">
        <h2 id={headingId}>Conversations</h2>
        <span className="spacer" />
        <Link to="/chat" className="btn btn-sm">
          <PlusIcon />
          New
        </Link>
      </div>
      {list.isPending && <p className="empty">Loading…</p>}
      {list.error && <p role="alert">{list.error.message}</p>}
      {list.data?.length === 0 && (
        <p className="empty">No conversations yet. Ask the orchestrator something to start one.</p>
      )}
      {list.data && list.data.length > 0 && (
        <ul className="chat-list-items">
          {list.data.map((c) => (
            <li key={c.conversation_id}>
              <Link
                to={`/chat/${encodeURIComponent(c.conversation_id)}`}
                aria-current={c.conversation_id === current ? "page" : undefined}
              >
                <span className="chat-list-title">{c.title}</span>
                <time className="chat-list-age" dateTime={c.updated_at}>
                  {listAge(c.updated_at, now)}
                </time>
              </Link>
            </li>
          ))}
        </ul>
      )}
    </aside>
  );
}
