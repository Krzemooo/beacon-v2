import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link, useOutletContext } from "react-router";
import { api, type SessionSummary } from "../api/client";
import { QuarantineButton } from "../components/QuarantineButton";
import { StatusChip } from "../components/StatusChip";
import type { PanelContext } from "../PanelLayout";
import { sessionsKey, useProjects, useSessions } from "../queries";
import { ago, sortSessions, upsertSession } from "../sessions";
import { tasksBySession, useTasks } from "../tasks";

const CLOCK_MS = 5_000;

export function BoardView() {
  // The stream, the title and the cache updates live in PanelLayout; this
  // page only shows what is in the ["sessions"] cache entry.
  const { connection, pointerOverTable } = useOutletContext<PanelContext>();
  const queryClient = useQueryClient();
  const query = useSessions();
  const sessions = query.data ?? [];
  // project_id -> slug, for the project links. The same ["projects"] entry the
  // Projects page uses; until it loads rows just show the reporter's text.
  const slugs = new Map(useProjects().data?.map((p) => [p.project_id, p.slug]));
  // session_id -> the task it holds, for the "task:" chip.
  const held = tasksBySession(useTasks().data ?? []);
  const [now, setNow] = useState(() => Date.now());

  useEffect(() => {
    const clock = window.setInterval(() => setNow(Date.now()), CLOCK_MS);
    return () => window.clearInterval(clock);
  }, []);

  // `seen` is the timestamp the row displayed: the server silences only
  // events up to it, never one that arrived meanwhile.
  const ack = useMutation({
    mutationFn: ({ sessionId, seen }: { sessionId: string; seen: string }) =>
      api.ack(sessionId, seen),
    onSuccess: (updated: SessionSummary) =>
      queryClient.setQueryData<SessionSummary[]>(sessionsKey, (current) =>
        upsertSession(current ?? [], updated, { inPlace: true }),
      ),
  });

  const alerting = sessions.filter((s) => s.alerting).length;
  const error = query.error ?? ack.error;

  return (
    <section>
      <div className="bar">
        <h2>Sessions</h2>
        <span className={`connection connection-${connection}`}>{connection}</span>
        <span className="spacer" />
        {alerting > 0 && <span className="needs-you">{alerting} need you</span>}
      </div>
      {error && <p role="alert">{error.message}</p>}
      {sessions.length === 0 ? (
        <p className="empty">No sessions yet. Connect a machine and start Claude Code.</p>
      ) : (
        <div
          className="table-wrap"
          onMouseEnter={() => (pointerOverTable.current = true)}
          onMouseLeave={() => {
            pointerOverTable.current = false;
            // catch up on the order we held back
            queryClient.setQueryData<SessionSummary[]>(
              sessionsKey,
              (current) => current && sortSessions(current),
            );
          }}
        >
          <table>
            <thead>
              <tr>
                <th>Status</th>
                <th>Machine</th>
                <th>Project</th>
                <th>Last message</th>
                <th>Seen</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {sessions.map((s) => (
                <tr
                  key={s.session_id}
                  className={[s.alerting && "alerting", s.stale && "stale"]
                    .filter(Boolean)
                    .join(" ")}
                >
                  <td>
                    <StatusChip status={s.status} />
                    {s.stale && <span className="chip chip-stale">stale</span>}
                  </td>
                  <td>{s.machine}</td>
                  <td title={s.cwd ?? undefined}>
                    {s.project_id && slugs.get(s.project_id) ? (
                      <Link
                        className="chip chip-project"
                        to={`/projects/${slugs.get(s.project_id)}`}
                      >
                        {s.project ?? slugs.get(s.project_id)}
                      </Link>
                    ) : (
                      (s.project ?? "—")
                    )}
                  </td>
                  <td className="message">
                    {held.has(s.session_id) && (
                      <Link className="chip chip-task" to={`/tasks/${held.get(s.session_id)!.task_id}`}>
                        task: {held.get(s.session_id)!.title}
                      </Link>
                    )}
                    {s.last_message ?? ""}
                  </td>
                  <td>
                    <time dateTime={s.last_event_received_at}>
                      {ago(s.last_event_received_at, now)}
                    </time>
                  </td>
                  <td>
                    {s.alerting && (
                      <button
                        type="button"
                        onClick={() =>
                          ack.mutate({
                            sessionId: s.session_id,
                            seen: s.last_event_received_at,
                          })
                        }
                      >
                        Ack
                      </button>
                    )}{" "}
                    {s.project_id && (
                      <QuarantineButton kind="session" id={s.session_id} label={s.session_id} />
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
