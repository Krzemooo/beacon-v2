import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { NavLink, Outlet } from "react-router";
import { api, type SessionSummary } from "./api/client";
import { chatKey } from "./chat";
import { kbKey } from "./kb";
import { ledgerKey, useLedgerHealth } from "./ledger";
import { sessionsKey, useSessions } from "./queries";
import { upsertSession } from "./sessions";
import { tasksKey } from "./tasks";

export type Connection = "connecting" | "live" | "reconnecting";

/** What the layout hands to the page below it (read with `useOutletContext`). */
export type PanelContext = {
  connection: Connection;
  /** True while the pointer is over the board table: rows then update in place. */
  pointerOverTable: { current: boolean };
};

/**
 * Header plus the single live stream.
 *
 * The EventSource lives here, not in a page, so it stays open while you move
 * between pages and the alert count and tab title keep following it.
 */
export function PanelLayout({ onLoggedOut }: { onLoggedOut: () => void }) {
  const queryClient = useQueryClient();
  const [connection, setConnection] = useState<Connection>("connecting");
  // A ref, not state: the stream handler reads the current value without the
  // effect having to re-subscribe whenever the pointer moves.
  const pointerOverTable = useRef(false);

  useEffect(() => {
    const stream = new EventSource("/api/stream");
    // The server says hello on every (re)connect. Anything published while
    // we were disconnected was missed, so re-read everything on screen.
    stream.addEventListener("hello", () => {
      setConnection("live");
      void queryClient.invalidateQueries();
    });
    // The server lost its database LISTEN connection and got it back:
    // the stream stayed open, but updates may have been missed in between.
    stream.addEventListener("resync", () => void queryClient.invalidateQueries());
    // One session changed: write it straight into the cache, no refetch.
    // Other kinds of frame are ignored, so the server can add new ones.
    stream.addEventListener("session", (event) => {
      const { session } = JSON.parse((event as MessageEvent<string>).data) as {
        session: SessionSummary;
      };
      queryClient.setQueryData<SessionSummary[]>(sessionsKey, (current) =>
        upsertSession(current ?? [], session, {
          inPlace: pointerOverTable.current,
        }),
      );
    });
    // A task changed (from the panel, a session's report or the worker's
    // lease sweep). The frame names only the task, so re-read the board and
    // any open task: every ["tasks", ...] query.
    stream.addEventListener("task", () => void queryClient.invalidateQueries({ queryKey: tasksKey }));
    // A ledger changed. The frame carries ids only (entries are untrusted
    // text), so re-read every ledger query: lists, review queue, health.
    stream.addEventListener("ledger", () => void queryClient.invalidateQueries({ queryKey: ledgerKey }));
    // The KB link's state changed (a poll, a write, a conflict, an ADR page).
    // The frame holds no page content: re-read every KB query.
    stream.addEventListener("kb", () => void queryClient.invalidateQueries({ queryKey: kbKey }));
    // A conversation changed (in another tab, or a continuation after an
    // Approve click). Ids only: re-read the chat queries.
    stream.addEventListener("chat", () => void queryClient.invalidateQueries({ queryKey: chatKey }));
    // A proposal was made, decided, run or expired: its card changes.
    stream.addEventListener("proposal", () =>
      void queryClient.invalidateQueries({ queryKey: chatKey }),
    );
    stream.onerror = () => {
      // EventSource retries by itself. It cannot see the HTTP status, so ask
      // whether the failure is an expired login rather than a network blip.
      setConnection("reconnecting");
      api
        .me()
        .then((state) => {
          if (!state.authenticated) onLoggedOut();
        })
        .catch(() => undefined);
    };
    return () => stream.close();
  }, [queryClient, onLoggedOut]);

  // Reading the same ["sessions"] query as the board: one cache entry, no
  // second request. Here (not in the board) so the title works on every page.
  const sessions = useSessions().data;
  const alerting = sessions?.filter((s) => s.alerting).length ?? 0;
  useEffect(() => {
    document.title = alerting > 0 ? `(${alerting}) Beacon` : "Beacon";
  }, [alerting]);

  const health = useLedgerHealth().data;
  const pending = health?.pending_reviews ?? 0;

  const context: PanelContext = { connection, pointerOverTable };
  return (
    <main>
      <header className="bar">
        <h1>Beacon</h1>
        <nav>
          <NavLink to="/sessions" className={tabClass}>
            Sessions
          </NavLink>
          <NavLink to="/tasks" className={tabClass}>
            Tasks
          </NavLink>
          <NavLink to="/machines" className={tabClass}>
            Machines
          </NavLink>
          <NavLink to="/projects" className={tabClass}>
            Projects
          </NavLink>
          <NavLink to="/chat" className={tabClass}>
            Chat
          </NavLink>
          <NavLink to="/review" className={tabClass}>
            Review
            {pending > 0 && (
              <span className="badge" aria-label={`${pending} waiting for review`}>
                {pending}
              </span>
            )}
          </NavLink>
          <NavLink to="/audit" className={tabClass}>
            Audit
          </NavLink>
          <NavLink to="/settings" className={tabClass}>
            Settings
          </NavLink>
        </nav>
        <span className="spacer" />
        <button type="button" onClick={() => api.logout().finally(onLoggedOut)}>
          Log out
        </button>
      </header>
      {health && health.default_partition_rows > 0 && (
        <p role="alert" className="banner">
          {health.default_partition_rows} ledger status entries landed in the default partition:
          the daily <code>ledger.partitions</code> job has not run or failed. Check the worker's
          log; the next run moves them.
        </p>
      )}
      <Outlet context={context} />
    </main>
  );
}

// NavLink sets aria-current="page" on the active link by itself.
const tabClass = ({ isActive }: { isActive: boolean }) => (isActive ? "tab active" : "tab");

export function NotFound() {
  return <p className="empty">Page not found.</p>;
}
