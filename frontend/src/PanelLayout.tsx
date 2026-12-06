import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { Link, NavLink, Outlet, useLocation } from "react-router";
import { api, type SessionSummary } from "./api/client";
import { chatKey } from "./chat";
import { BeaconMark, BellIcon, DotIcon, LogOutIcon, RingIcon } from "./components/icons";
import { MoreSheet, TabBar, useCloseOnNavigate } from "./components/MobileChrome";
import { SystemStatus } from "./components/SystemStatus";
import { TopbarSlotContext } from "./components/TopbarActions";
import { kbKey } from "./kb";
import { ledgerKey, useLedgerHealth } from "./ledger";
import { Badge, NAV, placeOf } from "./navigation";
import { projectSessionsRootKey, sessionsKey, useSessions } from "./queries";
import { sessionMessagesKey } from "./sessionMessages";
import { sessionKey } from "./sessionQueries";
import { applySessionUpdate } from "./sessions";
import { tasksKey } from "./tasks";
import { useIsMobile } from "./useIsMobile";

export type Connection = "connecting" | "live" | "reconnecting";

/** What the layout hands to the page below it (read with `useOutletContext`). */
export type PanelContext = {
  connection: Connection;
  /** True while the pointer is over the board table: rows then update in place. */
  pointerOverTable: { current: boolean };
};

/**
 * The app shell (sidebar, top bar, system status) plus the single live stream.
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
    // A session without a project is removed from the list instead: the list
    // shows linked sessions only, and this frame is how the panel learns that
    // a repository left its project.
    // Other kinds of frame are ignored, so the server can add new ones.
    stream.addEventListener("session", (event) => {
      const { session } = JSON.parse((event as MessageEvent<string>).data) as {
        session: SessionSummary;
      };
      queryClient.setQueryData<SessionSummary[]>(sessionsKey, (current) =>
        applySessionUpdate(current ?? [], session, {
          inPlace: pointerOverTable.current,
        }),
      );
      if (session.project_id === null) {
        // It may still be open on its own page (which keeps working for any
        // stored session) or listed under the project it just left.
        void queryClient.invalidateQueries({ queryKey: sessionKey(session.session_id) });
        void queryClient.invalidateQueries({ queryKey: projectSessionsRootKey });
      }
    });
    // A task changed (from the panel, a session's report or the worker's
    // lease sweep). The frame names only the task, so re-read the board and
    // any open task: every ["tasks", ...] query.
    stream.addEventListener(
      "task",
      () => void queryClient.invalidateQueries({ queryKey: tasksKey }),
    );
    // A ledger changed. The frame carries ids only (entries are untrusted
    // text), so re-read every ledger query: lists, review queue, health.
    stream.addEventListener(
      "ledger",
      () => void queryClient.invalidateQueries({ queryKey: ledgerKey }),
    );
    // The KB link's state changed (a poll, a write, a conflict, an ADR page).
    // The frame holds no page content: re-read every KB query.
    stream.addEventListener("kb", () => void queryClient.invalidateQueries({ queryKey: kbKey }));
    // A conversation changed (in another tab, or a continuation after an
    // Approve click). Ids only: re-read the chat queries.
    stream.addEventListener(
      "chat",
      () => void queryClient.invalidateQueries({ queryKey: chatKey }),
    );
    // A proposal was made, decided, run or expired: its card changes.
    stream.addEventListener(
      "proposal",
      () => void queryClient.invalidateQueries({ queryKey: chatKey }),
    );
    // A reply to a session was sent, cancelled or delivered. The frame names
    // the session and the message, but a list is cheap to re-read: refresh
    // every reply list on screen.
    stream.addEventListener(
      "session_message",
      () => void queryClient.invalidateQueries({ queryKey: sessionMessagesKey }),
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
  // The server's count of the review queue: the same number the Review page lists.
  const pending = health?.pending_reviews ?? 0;

  // Where page actions go (TopbarActions). State, not a ref: pages read it
  // through context and must re-render once the element exists.
  const [actionsSlot, setActionsSlot] = useState<HTMLElement | null>(null);

  const badges: Partial<Record<string, ReactNode>> = {
    "/sessions": alerting > 0 && <Badge count={alerting} label="need you" accent />,
    "/review": pending > 0 && <Badge count={pending} label="waiting for review" />,
  };

  const mobile = useIsMobile();
  const { pathname } = useLocation();
  const [moreOpen, setMoreOpen] = useState(false);
  const closeMore = () => setMoreOpen(false);
  useCloseOnNavigate(closeMore);
  const logOut = () => api.logout().finally(onLoggedOut);

  const context: PanelContext = { connection, pointerOverTable };
  const content = (
    <main className="content">
      {health && health.default_partition_rows > 0 && (
        <p role="alert" className="banner">
          {health.default_partition_rows} ledger status entries landed in the default partition: the
          daily <code>ledger.partitions</code> job has not run or failed. Check the worker's log;
          the next run moves them.
        </p>
      )}
      <Outlet context={context} />
    </main>
  );

  // A phone gets a short top bar and a tab bar at the bottom instead of the
  // sidebar (which would fill the first screen); see styles/mobile.css.
  if (mobile) {
    return (
      <TopbarSlotContext value={actionsSlot}>
        <div className="shell shell-mobile">
          <header className="m-topbar">
            <h1 className="m-title">{placeOf(pathname)?.label ?? "Beacon"}</h1>
            <span className="spacer" />
            <div className="topbar-actions" ref={setActionsSlot} />
            <span
              className={`live-dot live-dot-${connection}`}
              role="img"
              aria-label={CONNECTION_LABEL[connection]}
            />
          </header>
          {content}
          <TabBar badges={badges} moreOpen={moreOpen} onMore={() => setMoreOpen(true)} />
          {moreOpen && <MoreSheet connection={connection} onClose={closeMore} onLogOut={logOut} />}
        </div>
      </TopbarSlotContext>
    );
  }

  return (
    <TopbarSlotContext value={actionsSlot}>
      <div className="shell">
        <div className="sidebar">
          <div className="brand">
            <BeaconMark className="brand-mark" />
            <div>
              <h1 className="brand-name">Beacon</h1>
              <p className="brand-sub">Control room</p>
            </div>
          </div>
          <nav className="nav" aria-label="Main">
            {NAV.map(({ group, items }) => (
              <div key={group}>
                <p className="nav-group" id={`nav-${group.toLowerCase()}`}>
                  {group}
                </p>
                <ul className="nav-list" aria-labelledby={`nav-${group.toLowerCase()}`}>
                  {items.map(({ to, label, icon: Icon }) => (
                    <li key={to}>
                      {/* NavLink sets aria-current="page" on the active link by itself. */}
                      <NavLink to={to} className="nav-item">
                        <Icon />
                        {label}
                        {badges[to]}
                      </NavLink>
                    </li>
                  ))}
                </ul>
              </div>
            ))}
          </nav>
          <SystemStatus connection={connection} />
        </div>
        <div className="main-col">
          <header className="topbar">
            <Breadcrumb />
            <span className="spacer" />
            <div className="topbar-actions" ref={setActionsSlot} />
            <span className={`pill pill-live pill-live-${connection}`}>
              {connection === "live" ? <DotIcon /> : <RingIcon />}
              {CONNECTION_LABEL[connection]}
            </span>
            {alerting > 0 && (
              <Link to="/sessions" className="pill pill-accent">
                <BellIcon />
                {alerting} need you
              </Link>
            )}
            <button type="button" className="btn-ghost" onClick={logOut}>
              <LogOutIcon />
              Log out
            </button>
          </header>
          {content}
        </div>
      </div>
    </TopbarSlotContext>
  );
}

const CONNECTION_LABEL: Record<Connection, string> = {
  live: "Live",
  connecting: "Connecting",
  reconnecting: "Reconnecting",
};

/** "Monitor / Sessions": the group and page the current path belongs to. */
function Breadcrumb() {
  const place = placeOf(useLocation().pathname);
  return (
    <nav className="breadcrumb" aria-label="Breadcrumb">
      {place && (
        <ol>
          <li>{place.group}</li>
          <li aria-current="page">{place.label}</li>
        </ol>
      )}
    </nav>
  );
}

export function NotFound() {
  return <p className="empty">Page not found.</p>;
}
