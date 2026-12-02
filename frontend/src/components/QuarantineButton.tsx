import { useMutation } from "@tanstack/react-query";
import { ledgerApi } from "../api/ledger";
import { liveQuarantine, useQuarantines, useRefreshLedger } from "../ledger";

/**
 * Quarantine a machine's or a session's ledger entries in every project, or
 * lift it. The entries stay (the ledger is append-only); they drop out of
 * digests, search and checkpoints, and the panel marks them.
 */
export function QuarantineButton({
  kind,
  id,
  label,
}: {
  kind: "machine" | "session";
  id: string;
  label: string;
}) {
  const refresh = useRefreshLedger();
  const live = liveQuarantine(useQuarantines().data, kind, id);
  const toggle = useMutation({
    mutationFn: () =>
      live
        ? ledgerApi.lift(live.quarantine_id)
        : ledgerApi.quarantine({ source_kind: kind, source_id: id, reason: "from the panel" }),
    onSuccess: refresh,
  });

  return (
    <>
      {live && <span className="chip chip-quarantined">ledger quarantined</span>}
      <button
        type="button"
        className="btn-ghost btn-sm"
        disabled={toggle.isPending}
        onClick={() => toggle.mutate()}
        aria-label={`${live ? "Lift the ledger quarantine on" : "Quarantine the ledger entries of"} ${label}`}
        title={
          live
            ? "Its ledger entries show in digests and search again"
            : "Hide its ledger entries from digests, search and checkpoints"
        }
      >
        {live ? "Lift quarantine" : "Quarantine"}
      </button>
      {toggle.error && <span role="alert"> {toggle.error.message}</span>}
    </>
  );
}
