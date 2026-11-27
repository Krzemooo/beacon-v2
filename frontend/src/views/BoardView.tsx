import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError, type SessionSummary } from "../api/client";
import { StatusChip } from "../components/StatusChip";
import { ago, sortSessions, upsertSession } from "../sessions";

type Connection = "connecting" | "live" | "reconnecting";

// The stream only reports changes. Staleness changes with nothing happening
// (a machine just goes quiet), so the list is also re-read on this interval.
const REFRESH_MS = 30_000;
const CLOCK_MS = 5_000;

export function BoardView({ onLoggedOut }: { onLoggedOut: () => void }) {
  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [connection, setConnection] = useState<Connection>("connecting");
  const [error, setError] = useState<string | null>(null);
  const [now, setNow] = useState(() => Date.now());
  // A ref, not state: the stream handler reads the current value without the
  // effect having to re-subscribe whenever the pointer moves.
  const pointerOverTable = useRef(false);

  // useCallback keeps the same function object between renders, so the
  // effects below that depend on it do not re-run on every render.
  const handleError = useCallback(
    (err: unknown) => {
      if (err instanceof ApiError && err.status === 401) onLoggedOut();
      else setError(err instanceof Error ? err.message : String(err));
    },
    [onLoggedOut],
  );

  const load = useCallback(() => {
    api
      .sessions()
      .then((list) => {
        setSessions(sortSessions(list));
        setError(null);
      })
      .catch(handleError);
  }, [handleError]);

  useEffect(() => {
    const stream = new EventSource("/api/stream");
    // The server says hello on every (re)connect. Anything published while
    // we were disconnected was missed, so re-read the whole list.
    stream.addEventListener("hello", () => {
      setConnection("live");
      load();
    });
    // The server lost its database LISTEN connection and got it back:
    // the stream stayed open, but updates may have been missed in between.
    stream.addEventListener("resync", () => load());
    stream.addEventListener("session", (event) => {
      const { session } = JSON.parse((event as MessageEvent<string>).data) as {
        session: SessionSummary;
      };
      setSessions((current) =>
        upsertSession(current, session, { inPlace: pointerOverTable.current }),
      );
    });
    stream.onerror = () => {
      // EventSource retries by itself. It cannot see the HTTP status, so ask
      // whether the failure is an expired login rather than a network blip.
      setConnection("reconnecting");
      api
        .me()
        .then((state) => {
          if (!state.authenticated) onLoggedOut();
        })
        .catch(() => undefined);
    };
    const refresh = window.setInterval(load, REFRESH_MS);
    const clock = window.setInterval(() => setNow(Date.now()), CLOCK_MS);
    // The cleanup function runs when the view goes away.
    return () => {
      stream.close();
      window.clearInterval(refresh);
      window.clearInterval(clock);
    };
  }, [load, onLoggedOut]);

  const alerting = sessions.filter((s) => s.alerting).length;
  useEffect(() => {
    document.title = alerting > 0 ? `(${alerting}) Beacon` : "Beacon";
  }, [alerting]);

  function acknowledge(sessionId: string, seen: string) {
    api
      .ack(sessionId, seen)
      .then((updated) =>
        setSessions((current) => upsertSession(current, updated, { inPlace: true })),
      )
      .catch(handleError);
  }

  return (
    <section>
      <div className="bar">
        <h2>Sessions</h2>
        <span className={`connection connection-${connection}`}>{connection}</span>
        <span className="spacer" />
        {alerting > 0 && <span className="needs-you">{alerting} need you</span>}
      </div>
      {error && <p role="alert">{error}</p>}
      {sessions.length === 0 ? (
        <p className="empty">No sessions yet. Connect a machine and start Claude Code.</p>
      ) : (
        <div
          className="table-wrap"
          onMouseEnter={() => (pointerOverTable.current = true)}
          onMouseLeave={() => {
            pointerOverTable.current = false;
            setSessions(sortSessions); // catch up on the order we held back
          }}
        >
          <table>
            <thead>
              <tr>
                <th>Status</th>
                <th>Machine</th>
                <th>Project</th>
                <th>Last message</th>
                <th>Seen</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {sessions.map((s) => (
                <tr
                  key={s.session_id}
                  className={[s.alerting && "alerting", s.stale && "stale"]
                    .filter(Boolean)
                    .join(" ")}
                >
                  <td>
                    <StatusChip status={s.status} />
                    {s.stale && <span className="chip chip-stale">stale</span>}
                  </td>
                  <td>{s.machine}</td>
                  <td title={s.cwd ?? undefined}>{s.project ?? "—"}</td>
                  <td className="message">{s.last_message ?? ""}</td>
                  <td>
                    <time dateTime={s.last_event_received_at}>
                      {ago(s.last_event_received_at, now)}
                    </time>
                  </td>
                  <td>
                    {s.alerting && (
                      <button type="button" onClick={() => acknowledge(s.session_id, s.last_event_received_at)}>
                        Ack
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
