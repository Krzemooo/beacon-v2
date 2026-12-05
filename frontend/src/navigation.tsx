import type { ComponentType, ReactNode } from "react";
import {
  BoardIcon,
  ChatIcon,
  CheckSquareIcon,
  FolderIcon,
  ListIcon,
  MonitorIcon,
  PulseIcon,
  SlidersIcon,
} from "./components/icons";

export type NavItem = { to: string; label: string; icon: ComponentType };

/** The panel's pages, in their groups: the sidebar, and the breadcrumb are read from this. */
export const NAV: { group: string; items: NavItem[] }[] = [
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

/**
 * The phone's tab bar holds the pages used from a pocket; the rest sit behind
 * "More". Order is the bar's order.
 */
export const TAB_PATHS = ["/sessions", "/tasks", "/chat", "/review"];

const ALL = NAV.flatMap(({ group, items }) => items.map((item) => ({ group, ...item })));

/** The group and page a path belongs to ("/tasks/t1" is Tasks), or undefined. */
export function placeOf(pathname: string) {
  return ALL.find(({ to }) => pathname === to || pathname.startsWith(`${to}/`));
}

/** The pages that are not in the tab bar, in sidebar order. */
export const MORE_ITEMS: NavItem[] = ALL.filter(({ to }) => !TAB_PATHS.includes(to));

/** A count next to a nav item. The number is shown; the words are for screen readers. */
export function Badge({
  count,
  label,
  accent = false,
}: {
  count: number;
  label: string;
  accent?: boolean;
}): ReactNode {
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
