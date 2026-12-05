import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { useOutletContext } from "react-router";
import type { SessionSummary } from "../api/client";
import { MobileSessions } from "../components/sessions/MobileSessions";
import { NeedsYouCard } from "../components/sessions/NeedsYouCard";
import { SessionMonitor } from "../components/sessions/SessionMonitor";
import { SummaryStrip } from "../components/sessions/SummaryStrip";
import type { PanelContext } from "../PanelLayout";
import { sessionsKey, useProjects, useSessions } from "../queries";
import { sortSessions } from "../sessions";
import { tasksBySession, useTasks } from "../tasks";
import { useIsMobile } from "../useIsMobile";

const CLOCK_MS = 5_000;

export function BoardView() {
  // The stream, the title and the cache updates live in PanelLayout; this
  // page only shows what is in the ["sessions"] cache entry.
  const { pointerOverTable } = useOutletContext<PanelContext>();
  const queryClient = useQueryClient();
  const query = useSessions();
  const sessions = query.data ?? [];
  // project_id -> slug, for the project links. The same ["projects"] entry the
  // Projects page uses; until it loads rows just show the reporter's text.
  const slugs = new Map(useProjects().data?.map((p) => [p.project_id, p.slug]));
  // session_id -> the task it holds, for the "task:" chip.
  const held = tasksBySession(useTasks().data ?? []);
  const [now, setNow] = useState(() => Date.now());
  const mobile = useIsMobile();

  useEffect(() => {
    const clock = window.setInterval(() => setNow(Date.now()), CLOCK_MS);
    return () => window.clearInterval(clock);
  }, []);

  function onPointerOver(over: boolean) {
    pointerOverTable.current = over;
    if (!over) {
      // catch up on the order we held back
      queryClient.setQueryData<SessionSummary[]>(
        sessionsKey,
        (current) => current && sortSessions(current),
      );
    }
  }

  return (
    <section className="board">
      {/* On a phone the top bar already names the page. */}
      {!mobile && (
        <div className="bar page-title">
          <h2>Sessions</h2>
          <p className="meta">Every Claude Code and omp session Beacon has heard from.</p>
        </div>
      )}
      {query.error && <p role="alert">{query.error.message}</p>}
      {!query.data ? (
        !query.error && <p className="empty">Loading…</p>
      ) : mobile ? (
        <MobileSessions sessions={sessions} tasks={held} now={now} />
      ) : (
        <>
          <SummaryStrip sessions={sessions} now={now} />
          <div className="board-grid">
            <SessionMonitor
              sessions={sessions}
              tasks={held}
              slugs={slugs}
              now={now}
              onPointerOver={onPointerOver}
            >
              <p className="empty">
                No sessions yet. Connect a machine and start Claude Code or omp.
              </p>
            </SessionMonitor>
            <NeedsYouCard sessions={sessions} tasks={held} now={now} />
          </div>
        </>
      )}
    </section>
  );
}
