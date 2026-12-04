import { useMutation, useQueryClient } from "@tanstack/react-query";
import { LockIcon } from "../components/icons";
import { type ActionPolicy, chatApi, type Policy } from "../api/chat";
import { policiesKey, useActionPolicies } from "../chat";

const POLICIES: { value: Policy; label: string; help: string }[] = [
  { value: "auto", label: "Auto", help: "runs at once, in the chat turn" },
  { value: "confirm", label: "Confirm", help: "waits for your Approve on its card" },
  { value: "deny", label: "Deny", help: "refused; the model is told" },
];

const FLOOR_NOTE =
  "Never automatic (ADR-037, per-action execution policy): this action reaches into a " +
  "running session or grants a permission. Changing that needs a new decision record.";

/** `/settings/actions`: the panel alone, under the Settings heading. */
export function ActionPoliciesView() {
  return (
    <section className="page">
      <ActionPoliciesPanel />
    </section>
  );
}

/**
 * Settings -> Actions: which of the chat's actions run by themselves, wait
 * for a click, or are refused (ADR-037). A turn that read session text never
 * auto-runs anything, whatever is chosen here.
 */
export function ActionPoliciesPanel() {
  const query = useActionPolicies();
  return (
    <div className="card" id="actions">
      <div className="card-header">
        <h2 className="card-title">Actions</h2>
        <span className="kicker">Chat policy</span>
      </div>
      <p className="hint">
        What the chat may do when the model asks for it. A conversation that has read text
        reported by sessions always waits for your click, even under Auto.
      </p>
      {query.error && <p role="alert">{query.error.message}</p>}
      {!query.data ? (
        query.error ? null : (
          <p className="empty">Loading…</p>
        )
      ) : (
        <div className="table-wrap">
          <table className="policy-table stack">
            <thead>
              <tr>
                <th>Action</th>
                <th>Policy</th>
              </tr>
            </thead>
            <tbody>
              {query.data.map((row) => (
                <PolicyRow key={row.action} row={row} />
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function PolicyRow({ row }: { row: ActionPolicy }) {
  const queryClient = useQueryClient();
  const change = useMutation({
    mutationFn: (policy: Policy) => chatApi.setPolicy(row.action, policy),
    onSettled: () => queryClient.invalidateQueries({ queryKey: policiesKey }),
  });
  return (
    <tr>
      <td className="head">
        <code>{row.action}</code>
        <div className="hint">{row.description}</div>
      </td>
      <td className="full">
        <fieldset
          className="policy-options"
          aria-label={`Policy for ${row.action}`}
          disabled={change.isPending}
        >
          {POLICIES.map((p) => {
            const floored = !row.allowed.includes(p.value);
            return (
              <label key={p.value} title={floored ? FLOOR_NOTE : p.help}>
                <input
                  type="radio"
                  name={`policy-${row.action}`}
                  value={p.value}
                  checked={row.policy === p.value}
                  disabled={floored}
                  onChange={() => change.mutate(p.value)}
                />{" "}
                {p.label}
              </label>
            );
          })}
        </fieldset>
        {(row.hard_floor || row.is_default) && (
          <div className="policy-notes">
            {row.hard_floor && (
              <span className="chip">
                <LockIcon />
                Never auto (ADR-037).
              </span>
            )}
            {row.is_default && <span className="chip chip-stale">default</span>}
          </div>
        )}
        {change.error && <p role="alert">{change.error.message}</p>}
      </td>
    </tr>
  );
}
