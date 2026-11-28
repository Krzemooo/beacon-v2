import { useMutation, useQueryClient } from "@tanstack/react-query";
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
    <section>
      <div className="bar">
        <h2>Settings</h2>
      </div>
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
    <div className="panel" id="actions">
      <h2>Actions</h2>
      <p className="hint">
        What the chat may do when the model asks for it. A conversation that has read text
        reported by sessions always waits for your click, even under Auto.
      </p>
      {query.error && <p role="alert">{query.error.message}</p>}
      {!query.data ? (
        <p className="empty">Loading…</p>
      ) : (
        <table className="policy-table">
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
      <td>
        <code>{row.action}</code>
        <div className="hint">{row.description}</div>
      </td>
      <td>
        <fieldset aria-label={`Policy for ${row.action}`} disabled={change.isPending}>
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
        {row.hard_floor && <div className="hint">Never auto (ADR-037).</div>}
        {row.is_default && <div className="hint">default</div>}
        {change.error && <p role="alert">{change.error.message}</p>}
      </td>
    </tr>
  );
}
