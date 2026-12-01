import { createContext, useContext, type ReactNode } from "react";
import { createPortal } from "react-dom";

/**
 * Where page-level actions go: an element in the top bar, rendered by
 * `PanelLayout`. It is `null` until that element has mounted (the layout
 * keeps it in state, set by a ref callback, so pages re-render once it exists).
 */
export const TopbarSlotContext = createContext<HTMLElement | null>(null);

/**
 * Put a page's own actions (Tasks: "+ New task") in the top bar, between the
 * breadcrumb and the Live pill.
 *
 * A portal: the children stay part of the page's React tree (its state, its
 * handlers, its query hooks) while their DOM goes into the top bar. They go
 * away with the page. Outside the layout (no slot) nothing is rendered.
 */
export function TopbarActions({ children }: { children: ReactNode }) {
  const slot = useContext(TopbarSlotContext);
  return slot ? createPortal(children, slot) : null;
}
