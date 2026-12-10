import { useRef, type KeyboardEvent, type ReactNode } from "react";
import { useSearchParams } from "react-router";
import { useIsMobile } from "../../../useIsMobile";

/** What the explorer lists: the retrieval memory or the shared KB pages. */
export type Browse = "memory" | "pages";

/**
 * The explorer's place in the URL (`?tab=knowledge&browse=pages&item=…`), so a
 * link opens the same list and the same chunk or page. Switching lists drops
 * the item: an id of one list means nothing in the other.
 */
export function useExplorerParams() {
  const [params, setParams] = useSearchParams();
  const browse: Browse = params.get("browse") === "pages" ? "pages" : "memory";
  const item = params.get("item");
  const update = (changes: Record<string, string | null>) =>
    setParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        for (const [key, value] of Object.entries(changes)) {
          if (value === null) next.delete(key);
          else next.set(key, value);
        }
        return next;
      },
      // Picking a chunk is not a page of its own: Back leaves the tab, not the chunk.
      { replace: true },
    );
  return {
    browse,
    item,
    setBrowse: (to: Browse) => update({ browse: to === "memory" ? null : to, item: null }),
    setItem: (to: string | null) => update({ item: to }),
  };
}

/** The switch between the two lists, at the top of the filter column. */
export function BrowseNav({
  browse,
  counts,
  onBrowse,
}: {
  browse: Browse;
  counts: Partial<Record<Browse, number>>;
  onBrowse: (to: Browse) => void;
}) {
  const entries: [Browse, string][] = [
    ["memory", "Memory"],
    ["pages", "Shared pages"],
  ];
  return (
    <nav className="kn-browse" aria-label="Browse">
      {entries.map(([id, label]) => (
        <button
          key={id}
          type="button"
          className={browse === id ? "kn-browse-item active" : "kn-browse-item"}
          aria-current={browse === id ? "page" : undefined}
          onClick={() => onBrowse(id)}
        >
          {label}
          {counts[id] !== undefined && <span className="kn-count">{counts[id]}</span>}
        </button>
      ))}
    </nav>
  );
}

/**
 * Keyboard and Newer/Older navigation over the list's items: ↑/↓ on an item
 * picks its neighbour and moves focus to it, so the detail follows the focus.
 */
export function useListNav(
  ids: readonly string[],
  selected: string | null,
  select: (id: string) => void,
) {
  const list = useRef<HTMLOListElement>(null);
  const at = selected === null ? -1 : ids.indexOf(selected);
  const go = (index: number, focus: boolean) => {
    const id = ids[index];
    if (id === undefined) return;
    select(id);
    if (focus) {
      list.current?.querySelector<HTMLButtonElement>(`[data-item="${CSS.escape(id)}"]`)?.focus();
    }
  };
  return {
    list,
    previous: at > 0 ? () => go(at - 1, false) : null,
    next: at !== -1 && at < ids.length - 1 ? () => go(at + 1, false) : null,
    onKeyDown: (event: KeyboardEvent<HTMLButtonElement>, id: string) => {
      const step = event.key === "ArrowDown" ? 1 : event.key === "ArrowUp" ? -1 : 0;
      if (step === 0) return;
      event.preventDefault();
      go(ids.indexOf(id) + step, true);
    },
  };
}

/**
 * Filters | list | the picked item in full, side by side; the page does not
 * grow with the data, each column scrolls. On a phone the list and the item
 * take turns (with a way back) and the filters fold away.
 */
export function ExplorerLayout({
  label,
  nav,
  facets,
  list,
  detail,
  open,
  onBack,
}: {
  label: string;
  nav: ReactNode;
  facets: ReactNode;
  list: ReactNode;
  detail: ReactNode;
  // Something is picked: the phone shows it instead of the list.
  open: boolean;
  onBack: () => void;
}) {
  const mobile = useIsMobile();
  if (mobile) {
    return (
      <section className="card kn-explorer-phone" aria-label={label}>
        {open ? (
          <>
            <button type="button" className="btn-link kn-back" onClick={onBack}>
              ← Back to the list
            </button>
            {detail}
          </>
        ) : (
          <>
            {nav}
            <details className="kn-filters">
              <summary>Filters</summary>
              {facets}
            </details>
            {list}
          </>
        )}
      </section>
    );
  }
  return (
    <section className="card kn-explorer" aria-label={label}>
      <div className="kn-facets">
        {nav}
        {facets}
      </div>
      <div className="kn-list">{list}</div>
      <div className="kn-detail">{detail}</div>
    </section>
  );
}
