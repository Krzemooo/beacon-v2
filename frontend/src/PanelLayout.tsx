import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState, type ComponentType, type ReactNode } from "react";
import { Link, NavLink, Outlet, useLocation } from "react-router";
import { api, type SessionSummary } from "./api/client";
import { chatKey } from "./chat";
import {
  BeaconMark,
  BellIcon,
  BoardIcon,
  ChatIcon,
  CheckSquareIcon,
  DotIcon,
  FolderIcon,
  ListIcon,
  LogOutIcon,
  MonitorIcon,
  PulseIcon,
  RingIcon,
  SlidersIcon,
} from "./components/icons";
import { SystemStatus } from "./components/SystemStatus";
import { TopbarSlotContext } from "./components/TopbarActions";
import { kbKey } from "./kb";
import { ledgerKey, useLedgerHealth } from "./ledger";
import { sessionsKey, useSessions } from "./queries";
import { sessionMessagesKey } from "./sessionMessages";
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
    // A reply to a session was sent, cancelled or delivered. The frame names
    // the session and the message, but a list is cheap to re-read: refresh
    // every reply list on screen.
    stream.addEventListener("session_message", () =>
      void queryClient.invalidateQueries({ queryKey: sessionMessagesKey }),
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

  const context: PanelContext = { connection, pointerOverTable };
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
            <button
              type="button"
              className="btn-ghost"
              onClick={() => api.logout().finally(onLoggedOut)}
            >
              <LogOutIcon />
              Log out
            </button>
          </header>
          <main className="content">
            {health && health.default_partition_rows > 0 && (
              <p role="alert" className="banner">
                {health.default_partition_rows} ledger status entries landed in the default
                partition: the daily <code>ledger.partitions</code> job has not run or failed.
                Check the worker's log; the next run moves them.
              </p>
            )}
            <Outlet context={context} />
          </main>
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

type NavItem = { to: string; label: string; icon: ComponentType };

/** The sidebar, in its groups; the breadcrumb is read from the same list. */
const NAV: { group: string; items: NavItem[] }[] = [
  {
    group: "Monitor",
    items: [
      { to: "/sessions", label: "Sessions", icon: PulseIcon },
      { to: "/tasks", label: "Tasks", icon: BoardIcon },
      { to: "/machines", label: "Machines", icon: MonitorIcon },
      { to: "/projects", label: "Projects", icon: FolderIcon },
    ],
  },
  {
    group: "Orchestrate",
    items: [
      { to: "/chat", label: "Chat", icon: ChatIcon },
      { to: "/review", label: "Review", icon: CheckSquareIcon },
    ],
  },
  {
    group: "System",
    items: [
      { to: "/audit", label: "Audit", icon: ListIcon },
      { to: "/settings", label: "Settings", icon: SlidersIcon },
    ],
  },
];

/** "Monitor / Sessions": the group and page the current path belongs to. */
function Breadcrumb() {
  const { pathname } = useLocation();
  const place = NAV.flatMap(({ group, items }) => items.map((item) => ({ group, ...item }))).find(
    ({ to }) => pathname === to || pathname.startsWith(`${to}/`),
  );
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

/** A count next to a nav item. The number is shown; the words are for screen readers. */
function Badge({ count, label, accent = false }: { count: number; label: string; accent?: boolean }) {
  // The leading space keeps the link's name "Sessions 4 need you" (the flex
  // layout does not draw it).
  return (
    <>
      {" "}
      <span className={accent ? "badge badge-accent" : "badge"}>
        {count}
        <span className="visually-hidden"> {label}</span>
      </span>
    </>
  );
}

export function NotFound() {
  return <p className="empty">Page not found.</p>;
}
