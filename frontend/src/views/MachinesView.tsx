import { useCallback, useEffect, useState } from "react";
import { api, ApiError, type EnrollmentCreated, type MachineSummary } from "../api/client";
import { ago } from "../sessions";

export function MachinesView({ onLoggedOut }: { onLoggedOut: () => void }) {
  const [machines, setMachines] = useState<MachineSummary[]>([]);
  const [enrollment, setEnrollment] = useState<EnrollmentCreated | null>(null);
  const [confirming, setConfirming] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleError = useCallback(
    (err: unknown) => {
      if (err instanceof ApiError && err.status === 401) onLoggedOut();
      else setError(err instanceof Error ? err.message : String(err));
    },
    [onLoggedOut],
  );

  const load = useCallback(() => {
    api.machines().then(setMachines).catch(handleError);
  }, [handleError]);

  useEffect(load, [load]);

  function addMachine() {
    setCopied(false);
    api.enroll().then(setEnrollment).catch(handleError);
  }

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
    api
      .revoke(machineId)
      .then(load)
      .catch(handleError);
  }

  return (
    <section>
      {error && <p role="alert">{error}</p>}
      <div className="bar">
        <h2>Machines</h2>
        <span className="spacer" />
        <button type="button" onClick={addMachine}>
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
