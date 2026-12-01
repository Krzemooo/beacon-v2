import type { ComponentType } from "react";
import type { SessionEvent } from "../../api/client";
import {
  MESSAGE_LIMIT,
  collapseToolPairs,
  describeEvent,
  type EventStep,
  type StepState,
} from "../../eventText";
import { CheckIcon, ClockIcon, PauseIcon, XIcon } from "../icons";
import { EventContent } from "./EventContent";
import { KindChip } from "./EventParts";

// One icon and one word per state, so a step reads without its colour. The
// word is for screen readers; the icon is what sighted users see.
const STATES: Record<StepState, { Icon: ComponentType; word: string }> = {
  running: { Icon: ClockIcon, word: "running" },
  done: { Icon: CheckIcon, word: "done" },
  failed: { Icon: XIcon, word: "failed" },
  waiting: { Icon: PauseIcon, word: "waiting" },
};

function count(n: number, noun: string): string {
  return `${n} ${noun}${n === 1 ? "" : "s"}`;
}

/** HH:MM:SS in the browser's time zone; the full date is in the tooltip. */
function clock(iso: string): string {
  return new Date(iso).toLocaleTimeString([], {
    hourCycle: "h23",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

/**
 * The events a session sent most recently, newest first, as a timeline with
 * one row per step: a tool call's Pre and Post hooks are one row.
 */
export function EventTimeline({ events, cwd }: { events: SessionEvent[]; cwd: string | null }) {
  const steps = collapseToolPairs(events);
  return (
    <div className="card board-card">
      <div className="card-header board-head">
        <div>
          <h3 className="card-title">Recent events</h3>
          <p className="meta">
            {count(events.length, "event")} · {count(steps.length, "step")} · newest first · each
            message is cut to {MESSAGE_LIMIT} characters
          </p>
        </div>
      </div>
      {events.length === 0 ? (
        <p className="empty">This session has not sent an event yet.</p>
      ) : (
        <ol className="event-list" aria-label="Recent events">
          {steps.map((step) => (
            <StepRow key={step.event_id} step={step} cwd={cwd} />
          ))}
        </ol>
      )}
    </div>
  );
}

function StepRow({ step, cwd }: { step: EventStep; cwd: string | null }) {
  const description = describeEvent(step, { cwd });
  const { Icon, word } = STATES[step.state];
  return (
    <li className={`step step-${step.state}`}>
      <time
        className="step-time mono"
        dateTime={step.received_at}
        title={new Date(step.received_at).toLocaleString()}
      >
        {clock(step.received_at)}
      </time>
      <span className="step-state">
        <Icon />
        <span className="visually-hidden">State: {word}</span>
      </span>
      {/* The hook's own name is for the curious: a tooltip and a hidden word, not the headline. */}
      <KindChip description={description} title={step.hook_event_name ?? undefined} />
      <EventContent description={description} />
      {step.hook_event_name && <span className="visually-hidden">Hook: {step.hook_event_name}</span>}
    </li>
  );
}
