import type { SessionStatus } from "../api/client";

export function StatusChip({ status }: { status: SessionStatus }) {
  return <span className={`chip chip-${status}`}>{status}</span>;
}
