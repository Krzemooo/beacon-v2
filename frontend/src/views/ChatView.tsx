import { useQueryClient } from "@tanstack/react-query";
import {
  type FormEvent,
  Fragment,
  type KeyboardEvent,
  useEffect,
  useRef,
  useState,
} from "react";
import { Link, useNavigate, useParams } from "react-router";
import { type ChatMessage, chatApi, type Proposal, type TurnEvent } from "../api/chat";
import { ProposalCard } from "../components/ProposalCard";
import { ToolChip } from "../components/ToolChip";
import {
  aiStatusKey,
  chatKey,
  conversationKey,
  useAiStatus,
  useConversation,
  useConversations,
} from "../chat";

/** A tool call of the turn being streamed. */
type LiveTool = { id: string; name: string; preview: string; ok: boolean; running: boolean };

/** What the turn in progress has shown so far (before it is re-read from the server). */
type Live = {
  text: string;
  tools: LiveTool[];
  proposals: Proposal[];
  status: "thinking" | "loading_model" | null;
  model: string | null;
};

const EMPTY_LIVE: Live = { text: "", tools: [], proposals: [], status: null, model: null };

/**
 * The chat with the orchestrator model: conversations on the left, the
 * selected one on the right. One route, `/chat/:conversationId?`, so starting
 * a conversation does not remount the page in the middle of its first answer.
 */
export function ChatView() {
  const { conversationId } = useParams();
  const status = useAiStatus();
  const ai = status.data;

  return (
    <section className="chat">
      <aside className="chat-list">
        <ConversationList current={conversationId} />
      </aside>
      <div className="chat-main">
        {status.error && <p role="alert">{status.error.message}</p>}
        {ai && !ai.configured ? (
          <p className="empty" role="status">
            AI is not configured. Set <code>BEACON_AI_BASE_URL</code> and{" "}
            <code>BEACON_AI_MODEL</code> in Beacon's environment to use the chat (see the README).
            Everything else in Beacon works without it.
          </p>
        ) : (
          <Conversation id={conversationId} />
        )}
      </div>
    </section>
  );
}

function ConversationList({ current }: { current: string | undefined }) {
  const list = useConversations();
  return (
    <>
      <div className="bar">
        <h2>Chat</h2>
        <span className="spacer" />
        <Link to="/chat" className="button-link">
          New
        </Link>
      </div>
      {list.error && <p role="alert">{list.error.message}</p>}
      {list.data?.length === 0 && <p className="hint">No conversations yet.</p>}
      <ul className="conversation-list">
        {list.data?.map((c) => (
          <li key={c.conversation_id}>
            <Link
              to={`/chat/${c.conversation_id}`}
              aria-current={c.conversation_id === current ? "page" : undefined}
            >
              {c.title}
            </Link>
          </li>
        ))}
      </ul>
    </>
  );
}

function Conversation({ id }: { id: string | undefined }) {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const ai = useAiStatus().data;
  const query = useConversation(id);
  const conversation = query.data;

  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [live, setLive] = useState<Live>(EMPTY_LIVE);
  // While a turn streams, the stored messages are frozen as they were when it
  // started: the server saves the answer as it grows, and showing both the
  // saved copy and the live one would print it twice.
  const [frozen, setFrozen] = useState<ChatMessage[] | null>(null);
  const [pending, setPending] = useState<string | null>(null);
  const [banner, setBanner] = useState<{ kind: "offline" | "error"; text: string } | null>(null);
  const abort = useRef<AbortController | null>(null);
  // The conversation the running turn belongs to.
  const streamingFor = useRef<string | null>(null);
  const bottom = useRef<HTMLDivElement>(null);

  // A closed page stops reading the stream; the server then stops the turn.
  useEffect(() => () => abort.current?.abort(), []);
  // Moving to another conversation leaves the running turn behind. (Not on
  // the first message of a new one: that navigation is the turn's own.)
  useEffect(() => {
    if (streamingFor.current !== null && streamingFor.current !== id) abort.current?.abort();
    setBanner(null);
  }, [id]);
  useEffect(() => {
    bottom.current?.scrollIntoView?.({ block: "end" });
  }, [live.text, live.tools.length, conversation?.messages.length, pending]);

  async function send(text: string) {
    setBanner(null);
    let target = id;
    if (target === undefined) {
      // The first message starts a conversation, titled after it.
      const created = await chatApi.create({ title: text.slice(0, 80) });
      target = created.conversation_id;
      streamingFor.current = target;
      void navigate(`/chat/${target}`, { replace: true });
    }
    setFrozen(conversation?.messages ?? []);
    setPending(text);
    setLive({ ...EMPTY_LIVE, status: "thinking" });
    setBusy(true);
    const controller = new AbortController();
    abort.current = controller;
    streamingFor.current = target;
    try {
      for await (const event of chatApi.send(target, text, controller.signal)) {
        apply(event);
      }
    } catch (err) {
      if (!controller.signal.aborted) {
        setBanner({ kind: "error", text: err instanceof Error ? err.message : String(err) });
      }
    } finally {
      streamingFor.current = null;
      setBusy(false);
      await queryClient.invalidateQueries({ queryKey: chatKey });
      setFrozen(null);
      setPending(null);
      setLive(EMPTY_LIVE);
    }
  }

  function apply(event: TurnEvent) {
    switch (event.event) {
      case "status":
        if (event.data.state === "offline") {
          setBanner({ kind: "offline", text: event.data.detail ?? "the model endpoint is down" });
          void queryClient.invalidateQueries({ queryKey: aiStatusKey });
        } else if (event.data.state === "unconfigured") {
          setBanner({ kind: "error", text: "AI is not configured" });
        } else {
          setLive((l) => ({ ...l, status: event.data.state as Live["status"] }));
        }
        break;
      case "delta":
        setLive((l) => ({ ...l, status: null, text: l.text + event.data.text }));
        break;
      case "tool_call":
        setLive((l) => ({
          ...l,
          status: null,
          tools: [
            ...l.tools,
            {
              id: event.data.id,
              name: event.data.name,
              preview: event.data.args_preview,
              ok: true,
              running: true,
            },
          ],
        }));
        break;
      case "tool_result":
        setLive((l) => ({
          ...l,
          status: "thinking",
          tools: l.tools.map((t) =>
            t.id === event.data.id
              ? { ...t, running: false, ok: event.data.ok, preview: event.data.preview }
              : t,
          ),
        }));
        break;
      case "proposal":
        setLive((l) => ({ ...l, proposals: [...l.proposals, event.data] }));
        break;
      case "done":
        setLive((l) => ({ ...l, status: null, model: event.data.model }));
        break;
      case "error":
        setBanner({ kind: "error", text: `${event.data.kind}: ${event.data.detail}` });
        break;
    }
  }

  function submit(e: FormEvent) {
    e.preventDefault();
    const text = draft.trim();
    if (!text || busy) return;
    setDraft("");
    void send(text);
  }

  function onKeyDown(e: KeyboardEvent<HTMLTextAreaElement>) {
    // Enter sends, Shift+Enter is a new line.
    if (e.key === "Enter" && !e.shiftKey) submit(e);
  }

  const shown = frozen ?? conversation?.messages ?? [];
  const proposals = conversation?.proposals ?? [];
  // Cards sit under the answer whose tool call made them; the rest (made by
  // a message not shown yet) at the end.
  const shownIds = new Set(shown.map((m) => m.message_id));
  const liveIds = new Set(live.proposals.map((p) => p.proposal_id));
  const loose = proposals.filter(
    (p) => !(p.message_id && shownIds.has(p.message_id)) && !(busy && liveIds.has(p.proposal_id)),
  );
  const defaultModel = ai?.default_model ?? null;
  const modelName = conversation?.model ?? defaultModel;

  return (
    <div className="conversation">
      <div className="bar">
        <h2>{conversation?.title ?? (id ? "…" : "New conversation")}</h2>
        <span className="spacer" />
        {ai?.configured && (
          <label>
            Model{" "}
            <select
              value={conversation?.model ?? ""}
              disabled={!conversation || busy}
              onChange={(e) => {
                if (!id) return;
                void chatApi
                  .update(id, { model: e.target.value || null })
                  .then(() => queryClient.invalidateQueries({ queryKey: conversationKey(id) }));
              }}
            >
              <option value="">default ({defaultModel})</option>
              {ai.models
                .filter((m) => m !== defaultModel)
                .map((m) => (
                  <option key={m} value={m}>
                    {m}
                  </option>
                ))}
            </select>
          </label>
        )}
      </div>
      {ai?.configured && ai.reachable === false && !banner && (
        <p className="banner" role="status">
          Orchestrator offline: {ai.detail ?? "the model endpoint does not answer"}. Sessions,
          tasks and alerts keep working.
        </p>
      )}
      {banner && (
        <p className="banner" role="alert">
          {banner.kind === "offline"
            ? `Orchestrator offline: ${banner.text}. Sessions, tasks and alerts keep working.`
            : banner.text}
        </p>
      )}
      {query.error && <p role="alert">{query.error.message}</p>}
      <div className="messages" aria-live="polite">
        {shown.length === 0 && !pending && (
          <p className="hint">
            Ask about your sessions: "what is going on?", "why is this session stuck?", "create a
            task …".
          </p>
        )}
        {shown.map((m) => (
          <Fragment key={m.message_id}>
            <MessageView message={m} />
            {proposals
              .filter((p) => p.message_id === m.message_id)
              .map((p) => (
                <ProposalCard key={p.proposal_id} proposal={p} />
              ))}
          </Fragment>
        ))}
        {loose.map((p) => (
          <ProposalCard key={p.proposal_id} proposal={p} />
        ))}
        {pending && (
          <div className="message message-user">
            <div className="message-body">{pending}</div>
          </div>
        )}
        {busy && (
          <>
            {live.tools.map((t) => (
              <ToolChip
                key={t.id}
                name={t.name}
                preview={t.preview}
                ok={t.ok}
                running={t.running}
              />
            ))}
            {live.proposals.map((p) => (
              <ProposalCard key={p.proposal_id} proposal={latest(proposals, p)} />
            ))}
            {(live.text || live.status) && (
              <div className="message message-assistant">
                <div className="message-meta">{live.model ?? modelName}</div>
                <div className="message-body">
                  {live.text}
                  {live.status === "loading_model" && (
                    <span className="hint">loading model…</span>
                  )}
                  {live.status === "thinking" && !live.text && (
                    <span className="hint">thinking…</span>
                  )}
                </div>
              </div>
            )}
          </>
        )}
        <div ref={bottom} />
      </div>
      <form className="composer" onSubmit={submit}>
        <textarea
          aria-label="Message"
          value={draft}
          placeholder="Message the orchestrator (Enter to send, Shift+Enter for a new line)"
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={onKeyDown}
          rows={3}
          maxLength={8000}
        />
        <button type="submit" disabled={busy || !draft.trim() || !ai?.configured}>
          {busy ? "Answering…" : "Send"}
        </button>
      </form>
    </div>
  );
}

function MessageView({ message }: { message: ChatMessage }) {
  if (message.role === "tool") {
    return (
      <ToolChip
        name={message.tool_name ?? "tool"}
        preview={firstLine(message.content)}
        ok={!message.content?.startsWith('{"error"')}
        untrusted={message.untrusted}
        content={message.content}
      />
    );
  }
  if (message.role === "action_result") {
    return <p className="notice">{message.content}</p>;
  }
  if (message.role === "assistant" && !message.content) {
    // Only tool calls; their results show as chips.
    if (message.state === "complete") return null;
    return <p className="hint">(no answer: {message.state})</p>;
  }
  const mine = message.role === "user";
  return (
    <div className={`message ${mine ? "message-user" : "message-assistant"}`}>
      {!mine && (
        <div className="message-meta">
          {/* ADR-033: every answer says which model wrote it. */}
          {message.model}
          {message.state !== "complete" && <span className="hint"> ({message.state})</span>}
        </div>
      )}
      <div className="message-body">{message.content}</div>
    </div>
  );
}

/** The stored copy of a card streamed in this turn, once it has been re-read
(an Approve in another tab changes it while the turn still runs). */
function latest(stored: Proposal[], streamed: Proposal): Proposal {
  return stored.find((p) => p.proposal_id === streamed.proposal_id) ?? streamed;
}

function firstLine(text: string | null | undefined): string {
  const lines = (text ?? "").split("\n");
  // Skip the untrusted-data note and the fence markers: the chip should
  // preview the data itself.
  const line =
    lines.find((l) => l.trim() && !l.startsWith("The block below") && !l.startsWith("<<<")) ??
    "";
  return line.length > 100 ? `${line.slice(0, 99)}…` : line;
}
