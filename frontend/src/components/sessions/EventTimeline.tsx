import { useRef, useState, type ComponentType } from "react";
import type { SessionEvent } from "../../api/client";
import {
  collapseToolPairs,
  describeStep,
  isTurnHook,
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

/** Which steps the timeline lists: only prompts and answers (the default), or every one. */
type Shown = "important" | "all";

const SHOWN_LABELS: Record<Shown, string> = {
  important: "Prompts & answers",
  all: "All events",
};

/**
 * The events a session sent most recently, newest first, as a timeline with
 * one row per step: a tool call's Pre and Post hooks are one row. By default
 * only the prompts and the final answers are listed, because the tool calls
 * between them are noise; the toggle in the header lists everything. The
 * choice is this component's own state: it is not worth remembering.
 */
export function EventTimeline({ events, cwd }: { events: SessionEvent[]; cwd: string | null }) {
  const [shown, setShown] = useState<Shown>("important");
  const allButton = useRef<HTMLButtonElement>(null);
  // The "Show all events" link disappears with the empty state it sits in; focus moves to the
  // toggle's "All events" button, which stays, so a keyboard user is not dropped to the page top.
  const showAllFromEmpty = () => {
    setShown("all");
    allButton.current?.focus();
  };
  const steps = collapseToolPairs(events);
  // Filtered after the pairs are collapsed, so "steps" counts what a tool call really was.
  const listed = shown === "important" ? steps.filter((step) => isTurnHook(step.hook_event_name)) : steps;
  return (
    <div className="card board-card session-events">
      <div className="card-header board-head">
        <div>
          <h3 className="card-title">Recent events</h3>
          <p className="meta">
            {count(events.length, "event")} · {count(steps.length, "step")}
            {shown === "important" && ` · ${listed.length} shown`} · newest first · a message longer than
            the reporter's limit is cut and ends in …
          </p>
        </div>
        <span className="spacer" />
        <div className="view-toggle" role="group" aria-label="Events shown">
          {(Object.keys(SHOWN_LABELS) as Shown[]).map((choice) => (
            <button
              key={choice}
              ref={choice === "all" ? allButton : undefined}
              type="button"
              aria-pressed={shown === choice}
              onClick={() => setShown(choice)}
            >
              {SHOWN_LABELS[choice]}
            </button>
          ))}
        </div>
      </div>
      {events.length === 0 ? (
        <p className="empty">This session has not sent an event yet.</p>
      ) : listed.length === 0 ? (
        <p className="empty">
          No prompts or answers yet.{" "}
          <button type="button" className="btn-link" onClick={showAllFromEmpty}>
            Show all events
          </button>
        </p>
      ) : (
        <ol className="event-list" aria-label="Recent events">
          {listed.map((step) => (
            <StepRow key={step.event_id} step={step} cwd={cwd} />
          ))}
        </ol>
      )}
    </div>
  );
}

function StepRow({ step, cwd }: { step: EventStep; cwd: string | null }) {
  const { description, error } = describeStep(step, { cwd });
  const { Icon, word } = STATES[step.state];
  return (
    <li className={`step step-${step.state} msg-kind-${description.kind}`}>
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
      <EventContent description={description} error={error} />
      {step.hook_event_name && <span className="visually-hidden">Hook: {step.hook_event_name}</span>}
    </li>
  );
}
