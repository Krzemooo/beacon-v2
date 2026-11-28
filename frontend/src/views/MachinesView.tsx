import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../api/client";
import { QuarantineButton } from "../components/QuarantineButton";
import { machinesKey, useMachines } from "../queries";
import { ago } from "../sessions";

export function MachinesView() {
  const queryClient = useQueryClient();
  const query = useMachines();
  const machines = query.data ?? [];
  const [confirming, setConfirming] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);

  const enroll = useMutation({ mutationFn: api.enroll, onMutate: () => setCopied(false) });
  const revokeMachine = useMutation({
    mutationFn: api.revoke,
    // The machine list changed on the server: mark it stale and re-read it.
    onSuccess: () => queryClient.invalidateQueries({ queryKey: machinesKey }),
  });
  const enrollment = enroll.data;
  const error = query.error ?? enroll.error ?? revokeMachine.error;

  function copy(text: string) {
    // The Clipboard API needs a secure context (HTTPS or localhost); on plain
    // http the command is still there to select by hand.
    navigator.clipboard?.writeText(text).then(
      () => setCopied(true),
      () => undefined,
    );
  }

  function revoke(machineId: string) {
    setConfirming(null);
    revokeMachine.mutate(machineId);
  }

  return (
    <section>
      {error && <p role="alert">{error.message}</p>}
      <div className="bar">
        <h2>Machines</h2>
        <span className="spacer" />
        <button type="button" onClick={() => enroll.mutate()}>
          Add machine
        </button>
      </div>

      {enrollment && (
        <div className="enrollment">
          <p>
            Run this on the new machine (needs <code>curl</code> and <code>python3</code>). It works
            once, until {new Date(enrollment.expires_at).toLocaleTimeString()}.
          </p>
          <pre>
            <code>{enrollment.command}</code>
          </pre>
          <button type="button" onClick={() => copy(enrollment.command)}>
            {copied ? "Copied" : "Copy"}
          </button>
          <p className="hint">
            To report under another name than the hostname, append{" "}
            <code>--machine NAME</code>. If the machine's Python is 3.13 or newer and Beacon uses a
            private CA, put <code>BEACON_TLS_ALLOW_LEGACY_CA=1</code> before <code>sh</code>.
          </p>
        </div>
      )}

      {machines.length === 0 ? (
        <p className="empty">
          No enrolled machines. Machines set up with the shared ingest secret report without
          enrolling and are not listed here.
        </p>
      ) : (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Name</th>
                <th>Hostname</th>
                <th>Enrolled</th>
                <th>Last report</th>
                <th>Ledger</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {machines.map((m) => (
                <tr key={m.machine_id} className={m.revoked_at ? "stale" : undefined}>
                  <td>{m.name}</td>
                  <td>{m.hostname ?? "—"}</td>
                  <td>{ago(m.enrolled_at)} ago</td>
                  <td>{m.last_seen_at ? `${ago(m.last_seen_at)} ago` : "never"}</td>
                  <td>
                    <QuarantineButton kind="machine" id={m.machine_id} label={m.name} />
                  </td>
                  <td>
                    {m.revoked_at ? (
                      "revoked"
                    ) : confirming === m.machine_id ? (
                      <>
                        <button type="button" className="danger" onClick={() => revoke(m.machine_id)}>
                          Revoke {m.name}
                        </button>{" "}
                        <button type="button" onClick={() => setConfirming(null)}>
                          Cancel
                        </button>
                      </>
                    ) : (
                      <button type="button" onClick={() => setConfirming(m.machine_id)}>
                        Revoke
                      </button>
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
