import type { SessionStatus } from "../api/client";
import { CheckIcon, DotIcon, PauseIcon, RingIcon, XIcon } from "./icons";

// One icon per status, so the pill reads without its colour: a filled dot
// for working, a hollow ring for idle, pause for waiting, x for error and a
// check for done.
const ICONS = {
  working: DotIcon,
  idle: RingIcon,
  waiting: PauseIcon,
  error: XIcon,
  done: CheckIcon,
} satisfies Record<SessionStatus, unknown>;

/** A session's status: a rounded pill with an icon and the status word. */
export function StatusPill({ status }: { status: SessionStatus }) {
  const Icon = ICONS[status];
  return (
    <span className={`pill pill-${status}`}>
      <Icon />
      {status}
    </span>
  );
}
