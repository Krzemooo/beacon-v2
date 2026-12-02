import { useState } from "react";
import type { Audience } from "../../api/ledger";
import { useDigestPreview } from "../../ledger";

// The server's budget bounds (backend/src/beacon/ledger/digest.py).
const MIN_BUDGET = 500;
const MAX_BUDGET = 10_000;

/**
 * Exactly the text an agent of the chosen audience would get at session
 * start. Previewing moves nobody's "seen up to" cursor.
 */
export function DigestPreview({ slug }: { slug: string }) {
  const [audience, setAudience] = useState<Audience>("cloud");
  const [budget, setBudget] = useState(6000);
  const query = useDigestPreview(slug, audience, budget);

  return (
    <div className="card">
      <div className="card-header">
        <h2 className="card-title">Digest preview</h2>
        <span className="spacer" />
        <div className="row-form">
          <label>
            Audience{" "}
            <select value={audience} onChange={(e) => setAudience(e.target.value as Audience)}>
              <option value="cloud">cloud (shared entries only)</option>
              <option value="lan">lan (also lan-only and private)</option>
            </select>
          </label>
          <label>
            Budget{" "}
            <select value={budget} onChange={(e) => setBudget(Number(e.target.value))}>
              {[MIN_BUDGET, 2000, 5000, 6000, 8000, MAX_BUDGET].map((b) => (
                <option key={b} value={b}>
                  {b} characters
                </option>
              ))}
            </select>
          </label>
        </div>
      </div>
      {query.error && <p role="alert">{query.error.message}</p>}
      {query.isPending && <p className="empty">Loading…</p>}
      {query.data !== undefined && (
        <>
          <p className="hint">
            {query.data.length} of {budget} characters.
          </p>
          <pre className="text mono digest" aria-label="Digest">
            {query.data}
          </pre>
        </>
      )}
    </div>
  );
}
