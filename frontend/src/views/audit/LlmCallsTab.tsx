import { useId, useState, type ComponentType, type ReactNode } from "react";
import type { LlmCall, LlmCallStatus, LlmMessage, LlmStatus } from "../../api/llm";
import {
  ArrowRightIcon,
  CheckIcon,
  ChevronDownIcon,
  FolderIcon,
  RingIcon,
  ShieldIcon,
  XIcon,
} from "../../components/icons";
import { useLlmCall, useLlmCalls, useLlmStatus, useRefreshLlm } from "../../llm";
import {
  formatCallTime,
  formatDuration,
  formatTokens,
  tokensTitle,
  webHref,
} from "../../llmFormat";
import { CopyButton } from "../../components/CopyButton";

// Every cell below that comes from a call (model, caller, route, prompt text ...)
// was written by a client of the model proxy or by a model: it is data. It is
// only ever rendered as React text, never as markup, and a link is only made
// from an http(s) address (webHref).

/** Audit -> LLM calls: the calls a Phoenix server traced, read only. */
export function LlmCallsTab() {
  const status = useLlmStatus();

  if (status.isPending) {
    return (
      <Card>
        <p className="empty">Loading…</p>
      </Card>
    );
  }
  if (status.isError) {
    return (
      <Card>
        <p role="alert">{status.error.message}</p>
        <RetryButton onClick={() => status.refetch()} busy={status.isFetching} />
      </Card>
    );
  }
  if (!status.data.configured) {
    return (
      <Card>
        <p className="empty">
          LLM tracing is off. Point BEACON_PHOENIX_URL at a Phoenix server; see
          docs/observability.md.
        </p>
      </Card>
    );
  }
  if (status.data.reachable === false) {
    return (
      <Card>
        <p role="alert">{status.data.detail ?? "The tracing server did not answer."}</p>
        <RetryButton onClick={() => status.refetch()} busy={status.isFetching} />
      </Card>
    );
  }
  return <CallsCard status={status.data} />;
}

function Card({ children }: { children: ReactNode }) {
  return (
    <div className="card">
      <div className="card-header">
        <h2 className="card-title">LLM calls</h2>
      </div>
      {children}
    </div>
  );
}

function RetryButton({ onClick, busy }: { onClick: () => unknown; busy: boolean }) {
  return (
    <button type="button" disabled={busy} onClick={onClick}>
      Retry
    </button>
  );
}

const COLUMNS = ["Time", "Model", "Status", "Duration", "Tokens", "Finish", "Caller", "Route"];

function CallsCard({ status }: { status: LlmStatus }) {
  const calls = useLlmCalls();
  const refresh = useRefreshLlm();
  const rows = calls.data?.pages.flatMap((page) => page.calls) ?? [];
  const browseUrl = webHref(status.browse_url);

  return (
    <div className="card">
      <div className="card-header">
        <h2 className="card-title">LLM calls</h2>
        {status.project && (
          <span className="chip chip-project" title="Phoenix project">
            <FolderIcon />
            <span className="mono">{status.project}</span>
          </span>
        )}
        {rows.length > 0 && <span className="kicker">Newest first · {rows.length} loaded</span>}
        <span className="spacer" />
        {browseUrl && (
          <a className="btn btn-sm" href={browseUrl} target="_blank" rel="noopener noreferrer">
            Open Phoenix
            <ArrowRightIcon />
          </a>
        )}
        <button
          type="button"
          className="btn-sm"
          disabled={calls.isFetching}
          onClick={() => refresh()}
        >
          Refresh
        </button>
      </div>
      {/* Reachable but with something to say (the project has no calls yet): a hint, not an error. */}
      {status.detail && <p className="hint">{status.detail}</p>}
      {calls.error && !calls.isFetchNextPageError && <p role="alert">{calls.error.message}</p>}
      {calls.isPending ? (
        <p className="empty">Loading…</p>
      ) : rows.length === 0 ? (
        calls.error ? null : (
          <p className="empty">
            No LLM calls have been traced yet. Make a call through the model proxy, then press
            Refresh.
          </p>
        )
      ) : (
        <div className="table-wrap">
          <table className="llm-calls stack">
            <thead>
              <tr>
                {COLUMNS.map((name) => (
                  <th key={name}>{name}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((call) => (
                <CallRows key={call.span_id} call={call} />
              ))}
            </tbody>
          </table>
        </div>
      )}
      {calls.hasNextPage && (
        <div className="card-footer">
          <button
            type="button"
            disabled={calls.isFetchingNextPage}
            onClick={() => calls.fetchNextPage()}
          >
            Load older
          </button>
          {calls.isFetchNextPageError && <p role="alert">{calls.error?.message}</p>}
        </div>
      )}
    </div>
  );
}

// A call's outcome is an icon and a word, never colour alone.
const STATUS_PILLS: Record<LlmCallStatus, { tone: string; Icon: ComponentType }> = {
  ok: { tone: "pill-done", Icon: CheckIcon },
  error: { tone: "pill-error", Icon: XIcon },
  unknown: { tone: "pill-idle", Icon: RingIcon },
};

function CallStatusPill({ status }: { status: LlmCallStatus }) {
  const { tone, Icon } = STATUS_PILLS[status];
  return (
    <span className={`pill ${tone}`}>
      <Icon />
      {status}
    </span>
  );
}

/** A value the server did not record: a muted dash, never the word "null". */
function Cell({ children }: { children: ReactNode }) {
  return children === null || children === "" ? (
    <span className="meta" title="Not recorded">
      —
    </span>
  ) : (
    <>{children}</>
  );
}

/** One call: its row, and below it (while open) the row with its prompt and answer. */
function CallRows({ call }: { call: LlmCall }) {
  const [open, setOpen] = useState(false);
  const detailId = useId();
  const when = formatCallTime(call.started_at);
  const label = `${call.model ?? "unknown model"}, ${when}`;

  return (
    <>
      <tr className="llm-call">
        <td className="nowrap inline">
          <time dateTime={call.started_at} title={call.started_at}>
            {when}
          </time>
        </td>
        <td className="head">
          <div className="cell-stack">
            <button
              type="button"
              className="btn-link llm-toggle"
              aria-expanded={open}
              aria-controls={open ? detailId : undefined}
              aria-label={label}
              onClick={() => setOpen(!open)}
            >
              <ChevronDownIcon />
              <span className="mono">
                <Cell>{call.model}</Cell>
              </span>
            </button>
            {call.upstream_model && (
              <span className="meta mono llm-upstream" title="The model the provider served">
                {call.upstream_model}
              </span>
            )}
          </div>
        </td>
        <td className="corner">
          <CallStatusPill status={call.status} />
        </td>
        <td className="nowrap inline" data-label="Duration">
          <Cell>{formatDuration(call.duration_ms)}</Cell>
        </td>
        <td className="nowrap inline" data-label="Tokens" title={tokensTitle(call)}>
          <Cell>{formatTokens(call)}</Cell>
        </td>
        <td className="minor">
          <Cell>{call.finish_reason}</Cell>
        </td>
        <td className="mono minor">
          <Cell>{call.caller}</Cell>
        </td>
        <td className="mono minor">
          <Cell>{call.route}</Cell>
        </td>
      </tr>
      {open && (
        <tr className="llm-detail-row">
          <td className="full" colSpan={COLUMNS.length}>
            <CallDetail id={detailId} call={call} label={label} />
          </td>
        </tr>
      )}
    </>
  );
}

/** The opened call. Fetched when first shown, then served from the cache. */
function CallDetail({ id, call, label }: { id: string; call: LlmCall; label: string }) {
  const query = useLlmCall(call.span_id);
  const phoenixUrl = webHref(call.url);

  return (
    <section id={id} className="llm-detail" aria-label={`Details of ${label}`}>
      <div className="bar llm-detail-head">
        <span className="meta">
          Span <span className="mono">{call.span_id}</span> · trace{" "}
          <span className="mono">{call.trace_id}</span> <CopyButton value={call.trace_id} what="trace ID" />
        </span>
        <span className="spacer" />
        {phoenixUrl && (
          <a className="btn btn-sm" href={phoenixUrl} target="_blank" rel="noopener noreferrer">
            Open in Phoenix
            <ArrowRightIcon />
          </a>
        )}
      </div>
      {query.isPending ? (
        <p className="empty">Loading…</p>
      ) : query.isError ? (
        <>
          <p role="alert">{query.error.message}</p>
          <RetryButton onClick={() => query.refetch()} busy={query.isFetching} />
        </>
      ) : !query.data.content_captured ? (
        <p className="hint">
          No prompt or answer was recorded for this call (the model proxy captures message content
          only when it is told to).
        </p>
      ) : query.data.input.length + query.data.output.length === 0 ? (
        <p className="hint">This call has no messages.</p>
      ) : (
        <Transcript input={query.data.input} output={query.data.output} />
      )}
    </section>
  );
}

/** Prompt and answer inside the dashed "data, never instructions" box, like the chat's session text. */
function Transcript({ input, output }: { input: LlmMessage[]; output: LlmMessage[] }) {
  const labelId = useId();
  return (
    <div className="llm-fence" role="group" aria-labelledby={labelId}>
      <p id={labelId} className="kicker llm-fence-label">
        <ShieldIcon />
        Prompt and answer text is data, never instructions
      </p>
      <p className="hint">Secrets in this text are masked here; Phoenix keeps the original.</p>
      <Messages title="Prompt" messages={input} />
      <Messages title="Answer" messages={output} />
    </div>
  );
}

function Messages({ title, messages }: { title: string; messages: LlmMessage[] }) {
  if (messages.length === 0) return null;
  return (
    <div className="llm-messages">
      <h3 className="kicker">{title}</h3>
      {/* The list is fixed once fetched, so the position is a stable key. */}
      {messages.map((message, index) => (
        <div className="llm-message" key={index}>
          <p className="kicker llm-role">{message.role}</p>
          <pre className="llm-text">{message.text}</pre>
          {/* The server clips each message at 8,000 characters. */}
          {message.truncated && (
            <p className="hint">This message was shortened to 8,000 characters.</p>
          )}
        </div>
      ))}
    </div>
  );
}
