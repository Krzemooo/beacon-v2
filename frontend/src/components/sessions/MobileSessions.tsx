import { useState } from "react";
import { Link } from "react-router";
import type { SessionSummary, TaskSummary } from "../../api/client";
import { ago, needsYou } from "../../sessions";
import { CopyButton } from "../CopyButton";
import { StatusPill } from "../StatusPill";
import { MessageLine } from "./MessageLine";
import { AckButton, TaskChip, sessionPath, whereLabel } from "./SessionBits";

type Filter = "needs" | "working" | "all";

const EMPTY: Record<Filter, string> = {
  needs:
    "Nothing needs you. A session that waits, fails or finishes shows up here until you Ack it.",
  working: "No session is working right now.",
  all: "No sessions yet. Connect a machine and start Claude Code or omp.",
};

/**
 * The sessions page on a phone: a filter and a list of cards, not the four
 * summary tiles and a four-column table. It opens on "Needs you" when
 * something does, because that is what a phone is picked up for; a tap on a
 * card opens the session, and Ack is on the card.
 */
export function MobileSessions({
  sessions,
  tasks,
  now,
}: {
  sessions: SessionSummary[];
  /** session_id -> the task it holds. */
  tasks: Map<string, TaskSummary>;
  now: number;
}) {
  const needs = needsYou(sessions);
  const working = sessions.filter((s) => s.status === "working");
  // Chosen once, when the page opens: acking the last alert must not move the
  // list to another filter under the thumb.
  const [filter, setFilter] = useState<Filter>(needs.length > 0 ? "needs" : "all");
  const shown = { needs, working, all: sessions }[filter];
  const chips: { id: Filter; label: string; count: number }[] = [
    { id: "needs", label: "Needs you", count: needs.length },
    { id: "working", label: "Working", count: working.length },
    { id: "all", label: "All", count: sessions.length },
  ];

  return (
    <>
      <div className="filter-chips" role="group" aria-label="Show sessions">
        {chips.map(({ id, label, count }) => (
          <button
            key={id}
            type="button"
            className={filter === id ? "filter-chip active" : "filter-chip"}
            aria-pressed={filter === id}
            onClick={() => setFilter(id)}
          >
            {label}
            <span className="count">{count}</span>
          </button>
        ))}
      </div>
      {shown.length === 0 ? (
        <div className="empty">
          <p>{EMPTY[filter]}</p>
          {filter !== "all" && sessions.length > 0 && (
            <button type="button" onClick={() => setFilter("all")}>
              Show all sessions
            </button>
          )}
        </div>
      ) : (
        <ul className="scards">
          {shown.map((s) => (
            <SessionCard key={s.session_id} session={s} task={tasks.get(s.session_id)} now={now} />
          ))}
        </ul>
      )}
    </>
  );
}

function SessionCard({
  session: s,
  task,
  now,
}: {
  session: SessionSummary;
  task: TaskSummary | undefined;
  now: number;
}) {
  const classes = ["scard", `st-${s.status}`, s.alerting && "alerting", s.stale && "stale"];
  return (
    <li className={classes.filter(Boolean).join(" ")}>
      <div className="scard-top">
        <StatusPill status={s.status} />
        {s.stale && <span className="chip chip-stale">stale</span>}
        <span className="spacer" />
        <time className="seen mono" dateTime={s.last_event_received_at}>
          {ago(s.last_event_received_at, now)} ago
        </time>
      </div>
      {/* The title is the card's link: its ::after stretches over the card. */}
      <Link className="session-link scard-title" to={sessionPath(s.session_id)}>
        {whereLabel(s)}
      </Link>
      <MessageLine session={s} />
      <div className="scard-foot">
        {task && <TaskChip task={task} />}
        <span className="spacer" />
        <CopyButton value={s.session_id} text="Copy ID" what={`of ${whereLabel(s)}`} />
        {s.alerting && <AckButton session={s} />}
      </div>
    </li>
  );
}
