import { useEffect, useRef, useState, type ReactNode } from "react";
import { NavLink, useLocation } from "react-router";
import type { Connection } from "../PanelLayout";
import { MORE_ITEMS, NAV, TAB_PATHS, placeOf } from "../navigation";
import { LogOutIcon, MoreIcon, XIcon } from "./icons";
import { SystemStatus } from "./SystemStatus";

const TABS = NAV.flatMap(({ items }) => items).filter(({ to }) => TAB_PATHS.includes(to));

/**
 * The phone's navigation: a bar at the bottom of the screen, where the thumb
 * is. Four pages used from a pocket, and "More" for the rest.
 */
export function TabBar({
  badges,
  moreOpen,
  onMore,
}: {
  badges: Partial<Record<string, ReactNode>>;
  moreOpen: boolean;
  onMore: () => void;
}) {
  const { pathname } = useLocation();
  // "More" is where the current page is when no tab is.
  const inMore = MORE_ITEMS.some(({ to }) => placeOf(pathname)?.to === to);
  return (
    <nav className="tabbar" aria-label="Main">
      {TABS.map(({ to, label, icon: Icon }) => (
        <NavLink key={to} to={to} className="tab-item">
          <span className="tab-icon">
            <Icon />
          </span>
          <span className="tab-label">{label}</span>
          {/* After the label, so the link reads "Sessions 3 need you"; CSS draws it over the icon. */}
          {badges[to]}
        </NavLink>
      ))}
      <button
        type="button"
        className={inMore ? "tab-item tab-more active" : "tab-item tab-more"}
        aria-haspopup="dialog"
        aria-expanded={moreOpen}
        onClick={onMore}
      >
        <span className="tab-icon">
          <MoreIcon />
        </span>
        <span className="tab-label">More</span>
      </button>
    </nav>
  );
}

/**
 * What the tab bar has no room for: the other pages, the system status and
 * Log out, in a sheet that slides up over the page. It closes by the Close
 * button, the backdrop, Escape, or by going to a page.
 */
export function MoreSheet({
  connection,
  onClose,
  onLogOut,
}: {
  connection: Connection;
  onClose: () => void;
  onLogOut: () => void;
}) {
  const sheet = useRef<HTMLDivElement>(null);
  // Focus moves into the sheet once, when it opens, so a keyboard or a screen
  // reader starts there.
  useEffect(() => sheet.current?.focus(), []);
  // Escape closes it: a listener on the document, because the keypress goes to
  // whatever has focus.
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => event.key === "Escape" && onClose();
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onClose]);
  return (
    <>
      {/* The dimmed area is a real (unfocusable) button: a tap outside closes. */}
      <button
        type="button"
        className="sheet-backdrop"
        aria-label="Close menu"
        tabIndex={-1}
        onClick={onClose}
      />
      <div
        ref={sheet}
        className="sheet"
        role="dialog"
        aria-modal="true"
        aria-label="More"
        tabIndex={-1}
      >
        <div className="sheet-head">
          <h2 className="card-title">More</h2>
          <span className="spacer" />
          <button type="button" className="btn-ghost" onClick={onClose}>
            <XIcon />
            Close
          </button>
        </div>
        <ul className="sheet-list">
          {MORE_ITEMS.map(({ to, label, icon: Icon }) => (
            <li key={to}>
              <NavLink to={to} className="sheet-item" onClick={onClose}>
                <Icon />
                {label}
              </NavLink>
            </li>
          ))}
        </ul>
        <SystemStatus connection={connection} />
        <button type="button" className="sheet-logout" onClick={onLogOut}>
          <LogOutIcon />
          Log out
        </button>
      </div>
    </>
  );
}

/** Close the sheet when the page changes (a link in it, or the back button). */
export function useCloseOnNavigate(close: () => void) {
  const { pathname } = useLocation();
  const [seen, setSeen] = useState(pathname);
  if (seen !== pathname) {
    setSeen(pathname);
    close();
  }
}
