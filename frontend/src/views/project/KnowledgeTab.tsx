import { useRef, useState } from "react";
import { useKnowledgeInventory, useProjectKnowledge } from "../../kb";
import { BrowseNav, useExplorerParams } from "./knowledge/Explorer";
import { InventoryTiles } from "./knowledge/InventoryTiles";
import { MemoryBrowser } from "./knowledge/MemoryBrowser";
import { PagesBrowser } from "./knowledge/PagesBrowser";
import { PromptDrawer } from "./knowledge/PromptDrawer";

/**
 * What Beacon keeps for the project: counts of everything on top, then an
 * explorer over the retrieval memory the chat searches and the shared KB
 * pages (the text a hosted model may be given). The prompt a delegate would
 * get for a task opens in a side panel.
 */
export function KnowledgeTab({ slug }: { slug: string }) {
  const { browse, setBrowse } = useExplorerParams();
  const [promptOpen, setPromptOpen] = useState(false);
  const opener = useRef<HTMLButtonElement>(null);
  const inventory = useKnowledgeInventory(slug).data;
  const pages = useProjectKnowledge(slug).data;

  const nav = (
    <BrowseNav
      browse={browse}
      counts={{
        memory: inventory?.memory.reduce((a, row) => a + row.total, 0),
        pages: pages?.shared_total,
      }}
      onBrowse={setBrowse}
    />
  );
  return (
    <div className="kn">
      <InventoryTiles
        slug={slug}
        action={
          <button
            ref={opener}
            type="button"
            aria-haspopup="dialog"
            onClick={() => setPromptOpen(true)}
          >
            Prompt preview
          </button>
        }
      />
      {browse === "memory" ? (
        <MemoryBrowser slug={slug} nav={nav} />
      ) : (
        <PagesBrowser slug={slug} nav={nav} />
      )}
      {promptOpen && (
        <PromptDrawer
          slug={slug}
          onClose={() => {
            setPromptOpen(false);
            opener.current?.focus();
          }}
        />
      )}
    </div>
  );
}
