import type { AiStatus, ConversationDetail } from "../../api/chat";
import { shortTime, useSetConversationModel } from "../../chat";
import { DotIcon, XIcon } from "../icons";

/**
 * The top of the conversation pane: its title and start, the model it talks
 * to and whether that endpoint answers.
 */
export function ConversationHeader({
  id,
  conversation,
  ai,
  busy,
}: {
  id: string | undefined;
  conversation: ConversationDetail | undefined;
  ai: AiStatus | undefined;
  busy: boolean;
}) {
  return (
    <header className="chat-head">
      <div className="chat-head-title">
        <h2>{conversation?.title ?? (id ? "…" : "New conversation")}</h2>
        <p className="meta">
          {conversation && (
            <>
              Started{" "}
              <time dateTime={conversation.created_at}>{shortTime(conversation.created_at)}</time>
              {" · "}
            </>
          )}
          it proposes, you decide
        </p>
      </div>
      <span className="spacer" />
      {ai?.configured && id && conversation && (
        <ModelSelect id={id} conversation={conversation} ai={ai} busy={busy} />
      )}
      {ai?.configured && ai.reachable === true && (
        <span className="pill pill-done">
          <DotIcon />
          endpoint reachable
        </span>
      )}
      {ai?.configured && ai.reachable === false && (
        <span className="pill pill-error">
          <XIcon />
          endpoint unreachable
        </span>
      )}
    </header>
  );
}

function ModelSelect({
  id,
  conversation,
  ai,
  busy,
}: {
  id: string;
  conversation: ConversationDetail;
  ai: AiStatus;
  busy: boolean;
}) {
  const setModel = useSetConversationModel(id);
  const defaultModel = ai.default_model ?? null;
  const others = ai.models.filter((m) => m !== defaultModel);
  // One model to talk to is no choice: the select only appears with two.
  if (others.length === 0) return null;
  return (
    <div className="chat-model">
      <label>
        <span className="kicker">Model</span>
        <select
          value={conversation.model ?? ""}
          disabled={busy || setModel.isPending}
          onChange={(e) => setModel.mutate(e.target.value || null)}
        >
          <option value="">default ({defaultModel})</option>
          {others.map((m) => (
            <option key={m} value={m}>
              {m}
            </option>
          ))}
        </select>
      </label>
      {setModel.error && <p role="alert">{setModel.error.message}</p>}
    </div>
  );
}
