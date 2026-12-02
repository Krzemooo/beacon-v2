import { useMutation } from "@tanstack/react-query";
import type { ReactNode } from "react";
import {
  type AdrRequest,
  type KbPage,
  type KbWrite,
  type ResolveAction,
  kbApi,
  kbLink,
} from "../../api/kb";
import { useProjectKb, useRefreshKb } from "../../kb";
import { ago } from "../../sessions";

/** The project's KB tab: what Beacon knows of the project's KB space and its own pages there. */
export function KbCard({ slug }: { slug: string }) {
  const query = useProjectKb(slug);
  if (query.error) return <p role="alert">{query.error.message}</p>;
  const kb = query.data;
  if (!kb) return <p className="empty">Loading…</p>;

  if (!kb.enabled) {
    return (
      <div className="card">
        <div className="card-header">
          <h2 className="card-title">Knowledge base</h2>
        </div>
        <p className="empty">
          KB integration is off. Set <code>BEACON_KB_URL</code> to link projects to a knowledge
          base.
        </p>
      </div>
    );
  }
  if (!kb.kb_path) {
    return (
      <div className="card">
        <div className="card-header">
          <h2 className="card-title">Knowledge base</h2>
        </div>
        <p className="empty">
          This project has no KB path. Set one on the Overview tab (use Check first).
        </p>
      </div>
    );
  }

  const link = (path: string, label: ReactNode = path) => {
    const href = kbLink(kb.browse_url, path);
    return href ? (
      <a href={href} target="_blank" rel="noreferrer">
        {label}
      </a>
    ) : (
      <span className="mono">{label}</span>
    );
  };

  return (
    <>
      <div className="card">
        <div className="card-header">
          <h2 className="card-title">Knowledge base</h2>
        </div>
        <p className="hint">
          {link(kb.kb_path)} ·{" "}
          {kb.last_poll_at ? `last read ${ago(kb.last_poll_at)} ago` : "not read yet"}
          {!kb.writes_enabled && " · read-only (no BEACON_KB_WRITE_URL)"}
        </p>
        <h3 className="kicker">Accepted decisions</h3>
        <PageList pages={kb.adrs} link={link} empty="No accepted ADRs yet." />
        <h3 className="kicker">Canonical pages</h3>
        <PageList pages={kb.canonical} link={link} empty="No canonical pages." />
      </div>
      <OwnedPages pages={kb.owned} link={link} writable={kb.writes_enabled} />
      <AdrRequests requests={kb.adr_requests} link={link} />
    </>
  );
}

type LinkFn = (path: string, label?: ReactNode) => ReactNode;

function PageList({ pages, link, empty }: { pages: KbPage[]; link: LinkFn; empty: string }) {
  if (pages.length === 0) return <p className="empty">{empty}</p>;
  return (
    <ul className="page-list">
      {pages.map((page) => (
        <li key={page.path}>
          {link(page.path, page.title || page.path)}
          {page.title && <span className="hint mono"> {page.path}</span>}
        </li>
      ))}
    </ul>
  );
}

function OwnedPages({
  pages,
  link,
  writable,
}: {
  pages: KbWrite[];
  link: LinkFn;
  writable: boolean;
}) {
  const refresh = useRefreshKb();
  const resolve = useMutation({
    mutationFn: ({ id, action }: { id: number; action: ResolveAction }) =>
      kbApi.resolve(id, action),
    onSuccess: refresh,
  });
  const withheld = pages.reduce((sum, page) => sum + page.withheld_count, 0);

  return (
    <div className="card">
      <div className="card-header">
        <h2 className="card-title">Beacon's pages</h2>
      </div>
      <p className="hint">
        The digest and daily logs Beacon writes in <span className="mono">80-Agents/</span>. Beacon
        never overwrites a page someone else edited: it stops and asks here.
      </p>
      {withheld > 0 && (
        <p className="banner" role="status">
          {withheld} {withheld === 1 ? "entry" : "entries"} withheld (possible secret). Check the
          ledger; they stay out of the KB.
        </p>
      )}
      {pages.length === 0 ? (
        <p className="empty">Nothing written yet.</p>
      ) : (
        <ul className="ledger-list entry-list">
          {pages.map((page) => (
            <li key={page.id} className="card">
              <div className="card-title">
                <span className={`chip chip-kb-${page.state}`}>{page.state}</span> {link(page.path)}
              </div>
              <div className="card-meta">
                {page.written_at ? `written ${ago(page.written_at)} ago` : "never written"}
                {page.last_error && ` · ${page.last_error}`}
              </div>
              <PageActions
                page={page}
                writable={writable}
                busy={resolve.isPending}
                onAction={(action) => resolve.mutate({ id: page.id, action })}
              />
            </li>
          ))}
        </ul>
      )}
      {resolve.error && <p role="alert">{resolve.error.message}</p>}
    </div>
  );
}

function PageActions({
  page,
  writable,
  busy,
  onAction,
}: {
  page: KbWrite;
  writable: boolean;
  busy: boolean;
  onAction: (action: ResolveAction) => void;
}) {
  const button = (action: ResolveAction, label: string, title: string) => (
    <button
      type="button"
      className={action === "overwrite" ? "btn-danger btn-sm" : "btn-sm"}
      disabled={busy || (action !== "detach" && !writable)}
      title={title}
      aria-label={`${label} ${page.path}`}
      onClick={() => onAction(action)}
    >
      {label}
    </button>
  );
  if (page.state === "conflict") {
    return (
      <div className="actions">
        {button("overwrite", "Overwrite", "Replace the page with Beacon's version now")}
        {button("detach", "Detach", "Leave the page to its editor; Beacon stops writing it")}
      </div>
    );
  }
  if (page.state === "detached" || page.state === "error") {
    return (
      <div className="actions">
        {button("resume", "Resume", "Let Beacon write the page again from the next cycle")}
        {page.state === "error" && button("detach", "Detach", "Stop writing this page")}
      </div>
    );
  }
  return null;
}

function AdrRequests({ requests, link }: { requests: AdrRequest[]; link: LinkFn }) {
  const refresh = useRefreshKb();
  const retry = useMutation({ mutationFn: kbApi.retry, onSuccess: refresh });
  if (requests.length === 0) return null;
  return (
    <div className="card">
      <div className="card-header">
        <h2 className="card-title">ADR pages for accepted decisions</h2>
      </div>
      <ul className="ledger-list entry-list">
        {requests.map((request) => (
          <li key={request.id} className="card">
            <div className="card-title">
              <span className={`chip chip-kb-${request.state}`}>{request.state}</span>{" "}
              <strong className="mono">{request.subject}</strong> (#{request.ledger_seq})
              {request.kb_ref && <> → {link(request.kb_ref)}</>}
            </div>
            {request.error && <div className="card-meta">{request.error}</div>}
            {request.state === "failed" && (
              <button
                type="button"
                className="btn-sm"
                disabled={retry.isPending}
                aria-label={`Retry ADR for ${request.subject}`}
                onClick={() => retry.mutate(request.id)}
              >
                Retry
              </button>
            )}
          </li>
        ))}
      </ul>
      {retry.error && <p role="alert">{retry.error.message}</p>}
    </div>
  );
}
