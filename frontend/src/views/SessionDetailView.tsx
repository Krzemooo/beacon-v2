import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link, useParams } from "react-router";
import { ApiError, type SessionDetail, type SessionEvent } from "../api/client";
import { ArrowRightIcon } from "../components/icons";
import { QuarantineButton } from "../components/QuarantineButton";
import { MessageLine } from "../components/sessions/MessageLine";
import { AckButton, TaskChip, whereLabel } from "../components/sessions/SessionBits";
import { StatusPill } from "../components/StatusPill";
import { useProjects, useSessions } from "../queries";
import { sessionKey, useSession } from "../sessionQueries";
import { ago } from "../sessions";
import { tasksBySession, useTasks } from "../tasks";

const CLOCK_MS = 5_000;

/** One session: the board row's facts, and the events it sent most recently. */
export function SessionDetailView() {
  const { sessionId = "" } = useParams();
  const query = useSession(sessionId);

  if (query.error instanceof ApiError && query.error.status === 404) {
    return (
      <section>
        <BackLink />
        <p className="empty">No such session. Pick one from the board.</p>
      </section>
    );
  }
  if (query.error) {
    return (
      <section>
        <BackLink />
        <p role="alert">{query.error.message}</p>
      </section>
    );
  }
  if (!query.data) return <p className="empty">Loading…</p>;
  return <Detail session={query.data} />;
}

function BackLink() {
  return (
    <p>
      <Link className="back-link" to="/sessions">
        <ArrowRightIcon />
        Back to sessions
      </Link>
    </p>
  );
}

function Detail({ session: s }: { session: SessionDetail }) {
  const queryClient = useQueryClient();
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const clock = window.setInterval(() => setNow(Date.now()), CLOCK_MS);
    return () => window.clearInterval(clock);
  }, []);

  const slug = useProjects().data?.find((p) => p.project_id === s.project_id)?.slug;
  const task = tasksBySession(useTasks().data ?? []).get(s.session_id);

  // The stream writes a changed session into the ["sessions"] list only (it
  // carries no events). When the list knows a newer event than this page has,
  // re-read the page.
  const listed = useSessions().data?.find((x) => x.session_id === s.session_id);
  const listedAt = listed ? Date.parse(listed.last_event_received_at) : 0;
  const shownAt = Date.parse(s.last_event_received_at);
  useEffect(() => {
    if (listedAt > shownAt) {
      void queryClient.invalidateQueries({ queryKey: sessionKey(s.session_id) });
    }
  }, [listedAt, shownAt, s.session_id, queryClient]);

  return (
    <section className="session-page">
      <BackLink />
      <div className="session-head">
        <h2>{whereLabel(s)}</h2>
        <StatusPill status={s.status} />
        {s.stale && <span className="chip chip-stale">stale</span>}
        {s.alerting && <span className="pill pill-accent">needs you</span>}
        <span className="spacer" />
        <div className="actions">
          {s.alerting && <AckButton session={s} />}
          {s.project_id && (
            <QuarantineButton kind="session" id={s.session_id} label={whereLabel(s)} />
          )}
        </div>
      </div>

      <div className="card board-card">
        <div className="card-header board-head">
          <h3 className="card-title">Last message</h3>
        </div>
        <div className="session-body">
          <MessageLine status={s.status} message={s.last_message} />
          {task && <TaskChip task={task} />}
        </div>
      </div>

      <div className="card board-card">
        <div className="card-header board-head">
          <h3 className="card-title">Details</h3>
        </div>
        <dl className="facts session-body">
          <dt>Machine</dt>
          <dd>{s.machine}</dd>
          <dt>Project</dt>
          <dd>
            {slug ? (
              <Link to={`/projects/${encodeURIComponent(slug)}`}>{s.project ?? slug}</Link>
            ) : (
              (s.project ?? "none")
            )}
          </dd>
          <dt>Tool</dt>
          <dd>{s.tool}</dd>
          {s.cwd && (
            <>
              <dt>Directory</dt>
              <dd className="mono">{s.cwd}</dd>
            </>
          )}
          {s.git_branch && (
            <>
              <dt>Branch</dt>
              <dd className="mono">{s.git_branch}</dd>
            </>
          )}
          <dt>Last seen</dt>
          <dd>
            <time dateTime={s.last_event_received_at}>{ago(s.last_event_received_at, now)} ago</time>
          </dd>
          <dt>First seen</dt>
          <dd>
            <time dateTime={s.first_seen_at}>{new Date(s.first_seen_at).toLocaleString()}</time>
          </dd>
          {s.started_by_beacon && (
            <>
              <dt>Started by</dt>
              <dd>Beacon</dd>
            </>
          )}
        </dl>
      </div>

      <div className="card board-card">
        <div className="card-header board-head">
          <div>
            <h3 className="card-title">Recent events</h3>
            <p className="meta">Newest first · message text is reported by the session</p>
          </div>
        </div>
        {s.recent_events.length === 0 ? (
          <p className="empty">This session has not sent an event yet.</p>
        ) : (
          <ol className="event-list" aria-label="Recent events">
            {s.recent_events.map((event) => (
              <EventItem key={event.event_id} event={event} now={now} />
            ))}
          </ol>
        )}
      </div>
    </section>
  );
}

function EventItem({ event, now }: { event: SessionEvent; now: number }) {
  return (
    <li className={`event st-${event.status}`}>
      <StatusPill status={event.status} />
      <time className="seen mono" dateTime={event.received_at}>
        {ago(event.received_at, now)} ago
      </time>
      <MessageLine status={event.status} message={event.message} />
      {event.hook_event_name && <span className="hook mono">{event.hook_event_name}</span>}
    </li>
  );
}
