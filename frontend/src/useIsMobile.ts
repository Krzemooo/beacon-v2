import { useSyncExternalStore } from "react";

/**
 * The phone layout starts here. The stylesheet's `@media (max-width: 860px)`
 * rules (styles/mobile.css) use the same number: change both together.
 */
export const MOBILE_QUERY = "(max-width: 860px)";

function subscribe(onChange: () => void): () => void {
  const query = window.matchMedia(MOBILE_QUERY);
  query.addEventListener("change", onChange);
  return () => query.removeEventListener("change", onChange);
}

/**
 * True on a phone-sized window, and it follows a resize or a rotation.
 *
 * The panel renders one navigation or the other, not both hidden by CSS, so a
 * screen reader never meets two "Main" menus. `useSyncExternalStore` is the
 * way React reads a browser value that changes outside React.
 */
export function useIsMobile(): boolean {
  return useSyncExternalStore(
    subscribe,
    () => window.matchMedia(MOBILE_QUERY).matches,
    () => false,
  );
}
