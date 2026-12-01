import { CheckIcon, RingIcon } from "../components/icons";
import { useKbStatus } from "../kb";
import { ago } from "../sessions";
import { ActionPoliciesPanel } from "./ActionPoliciesPanel";

/** Settings: the KB link's state, and the chat's action policies. */
export function SettingsView() {
  return (
    <section className="page">
      <KbStatusPanel />
      <ActionPoliciesPanel />
    </section>
  );
}

function KbStatusPanel() {
  const query = useKbStatus();
  const status = query.data;
  return (
    <div className="card">
      <div className="card-header">
        <h2 className="card-title">Knowledge base</h2>
        {status && (
          <span className={status.enabled ? "pill pill-done" : "pill pill-idle"}>
            {status.enabled ? <CheckIcon /> : <RingIcon />}
            {status.enabled ? "enabled" : "off"}
          </span>
        )}
      </div>
      {query.error && <p role="alert">{query.error.message}</p>}
      {!status ? (
        query.error ? null : (
          <p className="empty">Loading…</p>
        )
      ) : !status.enabled ? (
        <p className="empty">
          KB integration is off. Set <code>BEACON_KB_URL</code> (and, for writes,{" "}
          <code>BEACON_KB_WRITE_URL</code>) in Beacon's environment; see the README.
        </p>
      ) : (
        <>
          <dl className="facts">
            <dt>Adapter</dt>
            <dd>{status.adapter}</dd>
            <dt>Writes</dt>
            <dd>{status.writes_enabled ? "on" : "off (read-only)"}</dd>
            <dt>Search tool</dt>
            <dd>{status.search_enabled ? "kb_search offered to agents" : "off"}</dd>
            <dt>Last poll</dt>
            <dd>{status.last_poll_at ? `${ago(status.last_poll_at)} ago` : "not yet"}</dd>
            <dt>Last good poll</dt>
            <dd>{status.last_ok_at ? `${ago(status.last_ok_at)} ago` : "not yet"}</dd>
            <dt>Pages</dt>
            <dd>
              {status.pages_total} listed, {status.pages_indexed} read
            </dd>
          </dl>
          {status.last_error && (
            <p role="alert" className="banner">
              Last poll failed: {status.last_error}
            </p>
          )}
        </>
      )}
    </div>
  );
}
