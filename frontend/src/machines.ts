import type { MachineSummary } from "./api/client";

/** What the Machines page says about one enrolled machine, as a word. */
export type MachineState = "reporting" | "stale" | "no report yet" | "revoked";

/**
 * A machine's state, derived from what the API gives: a revoked machine is
 * revoked; otherwise it is reporting while its last report is within the
 * staleness limit (the same limit the sidebar's "Machines" count uses).
 */
export function machineState(
  machine: MachineSummary,
  staleAfterSeconds: number,
  now: number,
): MachineState {
  if (machine.revoked_at) return "revoked";
  if (!machine.last_seen_at) return "no report yet";
  const silentFor = (now - Date.parse(machine.last_seen_at)) / 1000;
  return silentFor <= staleAfterSeconds ? "reporting" : "stale";
}
