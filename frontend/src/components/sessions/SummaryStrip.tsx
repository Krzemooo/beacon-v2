import type { ComponentType, ReactNode } from "react";
import { Link } from "react-router";
import type { SessionStatus, SessionSummary } from "../../api/client";
import { useHealth, useMachines } from "../../queries";
import {
  STATUS_ORDER,
  ago,
  countByStatus,
  needsYou,
  quietestMachine,
  span,
  staleSummary,
  tasksInFlight,
} from "../../sessions";
import { DEFAULT_STALE_AFTER_S, machineCounts } from "../../systemStatus";
import { useTasks } from "../../tasks";
import {
  BellIcon,
  BoardIcon,
  CheckIcon,
  ClockIcon,
  MonitorIcon,
  PauseIcon,
  PulseIcon,
  XIcon,
} from "../icons";

// The three statuses that can need you, with the same icon the status pill uses.
const NEED_ICONS = {
  waiting: PauseIcon,
  error: XIcon,
  done: CheckIcon,
} satisfies Partial<Record<SessionStatus, ComponentType>>;

/**
 * Five tiles: who needs you, how many sessions in which state, how many
 * tasks are moving, how many sessions went quiet, how many machines report.
 * Everything is derived from the lists the panel already holds (sessions,
 * tasks, machines); nothing is asked of the server for the strip alone.
 */
export function SummaryStrip({ sessions, now }: { sessions: SessionSummary[]; now: number }) {
  return (
    <section className="kpi-strip" aria-label="Summary">
      <NeedsYouTile sessions={sessions} now={now} />
      <SessionsTile sessions={sessions} />
      <TasksTile />
      <StaleTile sessions={sessions} />
      <MachinesTile now={now} />
    </section>
  );
}

function Tile({
  id,
  title,
  icon: Icon,
  highlight = false,
  children,
}: {
  id: string;
  title: string;
  icon: ComponentType;
  highlight?: boolean;
  children: ReactNode;
}) {
  return (
    // A group, not a region: the "Needs you" card below has the same name and is the landmark.
    <div className={highlight ? "kpi kpi-highlight" : "kpi"} role="group" aria-labelledby={id}>
      <div className="kpi-head">
        <h3 id={id} className="kicker">
          {title}
        </h3>
        <Icon />
      </div>
      {children}
    </div>
  );
}

function NeedsYouTile({ sessions, now }: { sessions: SessionSummary[]; now: number }) {
  const waiting = needsYou(sessions);
  const counts = countByStatus(waiting);
  return (
    <Tile id="kpi-needs-you" title="Needs you" icon={BellIcon} highlight>
      <p className="kpi-value">{waiting.length}</p>
      {waiting.length === 0 ? (
        <p className="kpi-note">Nothing is waiting for you.</p>
      ) : (
        <>
          <p className="kpi-chips">
            {(["waiting", "error", "done"] as const).map((status) => {
              const Icon = NEED_ICONS[status];
              return (
                counts[status] > 0 && (
                  <span key={status} className={`pill pill-${status}`}>
                    <Icon />
                    {counts[status]} {status}
                  </span>
                )
              );
            })}
          </p>
          <p className="kpi-note">
            Oldest unacknowledged: <strong>{ago(waiting[0].last_event_received_at, now)}</strong>
          </p>
        </>
      )}
    </Tile>
  );
}

function SessionsTile({ sessions }: { sessions: SessionSummary[] }) {
  const counts = countByStatus(sessions);
  return (
    <Tile id="kpi-sessions" title="Sessions" icon={PulseIcon}>
      <p className="kpi-value">{sessions.length}</p>
      {/* The bar is the picture; the legend below says the same in words. */}
      <div className="stack-bar" aria-hidden="true">
        {STATUS_ORDER.map((status) => (
          <span key={status} className={`seg st-${status}`} style={{ flexGrow: counts[status] }} />
        ))}
      </div>
      <ul className="legend">
        {STATUS_ORDER.map((status) => (
          <li key={status} className={`st-${status}`}>
            <span className="swatch" aria-hidden="true" />
            {status} <strong>{counts[status]}</strong>
          </li>
        ))}
      </ul>
    </Tile>
  );
}

function TasksTile() {
  const query = useTasks();
  const flight = tasksInFlight(query.data ?? []);
  return (
    <Tile id="kpi-tasks" title="Tasks in flight" icon={BoardIcon}>
      {query.error ? (
        <p role="alert">{query.error.message}</p>
      ) : !query.data ? (
        <p className="kpi-note">Loading…</p>
      ) : (
        <>
          <p className="kpi-value">{flight.inProgress}</p>
          <p className="kpi-note">
            in progress, <strong>{flight.blocked}</strong> blocked
            <br />
            <strong>{flight.review}</strong> in review · <strong>{flight.queued}</strong> queued
          </p>
          <Link to="/tasks">Open the board</Link>
        </>
      )}
    </Tile>
  );
}

function StaleTile({ sessions }: { sessions: SessionSummary[] }) {
  const stale = staleSummary(sessions);
  const quantifier = stale.count === 2 ? "both" : stale.count > 2 ? "all" : "";
  const on = stale.machines.length === 1 ? "on" : "across";
  return (
    <Tile id="kpi-stale" title="Stale" icon={ClockIcon}>
      <p className="kpi-value">{stale.count}</p>
      {stale.count === 0 ? (
        <p className="kpi-note">Every live session reported within its project&rsquo;s limit.</p>
      ) : (
        <p className="kpi-note">
          no report past the project&rsquo;s limit
          <br />
          {quantifier} {on} <strong>{stale.machines.join(", ")}</strong>
        </p>
      )}
    </Tile>
  );
}

function MachinesTile({ now }: { now: number }) {
  const machines = useMachines();
  const health = useHealth();
  // The same threshold the sidebar's machine count uses.
  const staleAfter = health.data?.stale_after_seconds ?? DEFAULT_STALE_AFTER_S;
  const counts = machineCounts(machines.data ?? [], staleAfter, now);
  const quietest = quietestMachine(machines.data ?? []);
  const share = counts.total > 0 ? Math.round((counts.reporting / counts.total) * 100) : 0;
  return (
    <Tile id="kpi-machines" title="Machines" icon={MonitorIcon}>
      {machines.error ? (
        <p role="alert">{machines.error.message}</p>
      ) : !machines.data ? (
        <p className="kpi-note">Loading…</p>
      ) : counts.total === 0 ? (
        <>
          <p className="kpi-value">0</p>
          <p className="kpi-note">No machine is enrolled.</p>
          <Link to="/machines">Add a machine</Link>
        </>
      ) : (
        <>
          <p className="kpi-value">
            {counts.reporting}
            <span className="kpi-of"> / {counts.total}</span>
          </p>
          <span className="meter" aria-hidden="true">
            <span style={{ width: `${share}%` }} />
          </span>
          <p className="kpi-note">
            reported in the last {span(staleAfter)}
            {quietest && (
              <>
                <br />
                <strong>{quietest.name}</strong>{" "}
                {quietest.lastSeenAt ? `last seen ${ago(quietest.lastSeenAt, now)} ago` : "never seen"}
              </>
            )}
          </p>
        </>
      )}
    </Tile>
  );
}
