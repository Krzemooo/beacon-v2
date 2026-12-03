import { useQueryClient } from "@tanstack/react-query";
import { Fragment, useEffect, useRef, useState } from "react";
import { useNavigate, useParams } from "react-router";
import { type ChatMessage, chatApi, type Proposal, type TurnEvent } from "../api/chat";
import { ProposalCard } from "../components/ProposalCard";
import { Composer } from "../components/chat/Composer";
import { ConversationHeader } from "../components/chat/ConversationHeader";
import { ConversationList } from "../components/chat/ConversationList";
import { ChatMarkdown, OrchestratorMessage, StoredMessage } from "../components/chat/Message";
import { ToolCallRow } from "../components/chat/ToolCallRow";
import { aiStatusKey, chatKey, useAiStatus, useConversation } from "../chat";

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
 * selected one on the right, in one card. One route, `/chat/:conversationId?`,
 * so starting a conversation does not remount the page in the middle of its
 * first answer.
 */
export function ChatView() {
  const { conversationId } = useParams();
  const status = useAiStatus();
  const ai = status.data;

  return (
    <div className="card chat">
      <ConversationList current={conversationId} />
      <section className="chat-pane" aria-label="Conversation">
        {status.error && <p role="alert">{status.error.message}</p>}
        {ai && !ai.configured ? (
          <p className="empty chat-off" role="status">
            AI is not configured. Set <code>BEACON_AI_BASE_URL</code> and{" "}
            <code>BEACON_AI_MODEL</code> in Beacon's environment to use the chat (see the README).
            Everything else in Beacon works without it.
          </p>
        ) : (
          <Conversation id={conversationId} />
        )}
      </section>
    </div>
  );
}

function Conversation({ id }: { id: string | undefined }) {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const ai = useAiStatus().data;
  const query = useConversation(id);
  const conversation = query.data;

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
      let created;
      try {
        created = await chatApi.create({ title: text.slice(0, 80) });
      } catch (err) {
        setBanner({ kind: "error", text: err instanceof Error ? err.message : String(err) });
        return;
      }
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

  const shown = frozen ?? conversation?.messages ?? [];
  const proposals = conversation?.proposals ?? [];
  // Cards sit under the answer whose tool call made them; the rest (made by
  // a message not shown yet) at the end.
  const shownIds = new Set(shown.map((m) => m.message_id));
  const liveIds = new Set(live.proposals.map((p) => p.proposal_id));
  const loose = proposals.filter(
    (p) => !(p.message_id && shownIds.has(p.message_id)) && !(busy && liveIds.has(p.proposal_id)),
  );
  const modelName = conversation?.model ?? ai?.default_model ?? null;
  const loading = id !== undefined && query.isPending && !busy;

  return (
    <>
      <ConversationHeader id={id} conversation={conversation} ai={ai} busy={busy} />
      {ai?.configured && ai.reachable === false && !banner && (
        <p className="banner chat-banner" role="status">
          Orchestrator offline: {ai.detail ?? "the model endpoint does not answer"}. Sessions,
          tasks and alerts keep working.
        </p>
      )}
      {banner && (
        <p className="banner chat-banner" role="alert">
          {banner.kind === "offline"
            ? `Orchestrator offline: ${banner.text}. Sessions, tasks and alerts keep working.`
            : banner.text}
        </p>
      )}
      {/* A log: a screen reader announces what is added (a new message, a
          card), not the whole list again. The answer being streamed is
          aria-busy, so it is read once it is complete. */}
      <div className="chat-log" role="log" aria-label="Messages">
        {query.error && <p role="alert">{query.error.message}</p>}
        {loading && <p className="empty">Loading the conversation…</p>}
        {!loading && !query.error && shown.length === 0 && !pending && (
          <p className="empty">
            Ask about your sessions: "what is going on?", "why is this session stuck?", "create a
            task …". It proposes changes; nothing runs until you approve.
          </p>
        )}
        {shown.map((m) => (
          <Fragment key={m.message_id}>
            <StoredMessage message={m} />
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
          <div className="msg-user">
            <span className="visually-hidden">You:</span>
            <div className="msg-body">{pending}</div>
          </div>
        )}
        {busy && (
          <>
            {live.tools.map((t) => (
              <ToolCallRow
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
              <OrchestratorMessage model={live.model ?? modelName} streaming>
                {live.text && (
                  <ChatMarkdown
                    text={live.text}
                    tail={<span className="chat-cursor" aria-hidden="true" />}
                  />
                )}
                {live.status === "loading_model" && <span className="hint">loading model…</span>}
                {live.status === "thinking" && !live.text && (
                  <span className="hint">thinking…</span>
                )}
                {!live.text && <span className="chat-cursor" aria-hidden="true" />}
              </OrchestratorMessage>
            )}
          </>
        )}
        <div ref={bottom} />
      </div>
      <Composer busy={busy} disabled={!ai?.configured} onSend={(text) => void send(text)} />
    </>
  );
}

/** The stored copy of a card streamed in this turn, once it has been re-read
(an Approve in another tab changes it while the turn still runs). */
function latest(stored: Proposal[], streamed: Proposal): Proposal {
  return stored.find((p) => p.proposal_id === streamed.proposal_id) ?? streamed;
}
