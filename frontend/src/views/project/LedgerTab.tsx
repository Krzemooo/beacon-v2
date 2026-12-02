import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import { PlusIcon } from "../../components/icons";
import {
  DECIDABLE,
  type LedgerEntry,
  type LedgerEntryIn,
  WRITABLE_TYPES,
  ledgerApi,
  newUlid,
} from "../../api/ledger";
import {
  authorLabel,
  bodyText,
  typeLabel,
  useLedgerCurrent,
  useLedgerEntries,
  useLedgerSearch,
  useRefreshLedger,
} from "../../ledger";
import { ago } from "../../sessions";

// The filters offered above the list: label -> the API's `types` value.
const FILTERS: [string, string][] = [
  ["All", ""],
  ["Decisions", "decision,convention"],
  ["Questions", "question,answer"],
  ["Findings", "finding"],
  ["Handoffs", "handoff"],
  ["Status", "status"],
  ["Checkpoints", "checkpoint"],
];

/**
 * The project's ledger, newest first. Entries are agent-written text: they
 * are rendered as text only (React escapes it), never as HTML or links.
 */
export function LedgerTab({ slug, archived }: { slug: string; archived: boolean }) {
  const [types, setTypes] = useState("");
  const [typed, setTyped] = useState("");
  const [search, setSearch] = useState("");
  const listed = useLedgerEntries(slug, { types });
  const found = useLedgerSearch(slug, search);
  const query = search ? found : listed;
  const entries = query.data ?? [];
  // A proposal stays `proposed` in the log forever (nothing is edited); it is
  // open only while the compacted view still lists it as a subject's pending one.
  const open = new Set(
    (useLedgerCurrent(slug).data ?? []).flatMap((item) => (item.pending ? [item.pending.id] : [])),
  );

  return (
    <>
      {!archived && <AppendForm slug={slug} />}
      <div className="card">
        <div className="card-header">
          <h2 className="card-title">Ledger</h2>
          <span className="spacer" />
          <label className="inline-field">
            Show{" "}
            <select
              value={types}
              disabled={search !== ""}
              onChange={(e) => setTypes(e.target.value)}
            >
              {FILTERS.map(([label, value]) => (
                <option key={label} value={value}>
                  {label}
                </option>
              ))}
            </select>
          </label>
          <form
            className="row-form"
            role="search"
            onSubmit={(event) => {
              event.preventDefault();
              setSearch(typed.trim());
            }}
          >
            <input
              aria-label="Search the ledger"
              placeholder="Search"
              value={typed}
              maxLength={200}
              onChange={(e) => setTyped(e.target.value)}
            />
            {search && (
              <button
                type="button"
                className="btn-ghost"
                onClick={() => {
                  setTyped("");
                  setSearch("");
                }}
              >
                Clear
              </button>
            )}
          </form>
        </div>
        {query.error && <p role="alert">{query.error.message}</p>}
        {query.isPending && query.fetchStatus !== "idle" ? (
          <p className="empty">Loading…</p>
        ) : entries.length === 0 ? (
          <p className="empty">
            {search
              ? "Nothing matches."
              : "No entries yet. Agents write with beacon-log or the ledger_append MCP tool."}
          </p>
        ) : (
          <ul className="ledger-list entry-list">
            {entries.map((entry) => (
              <EntryRow key={entry.id} slug={slug} entry={entry} open={open.has(entry.id)} />
            ))}
          </ul>
        )}
      </div>
    </>
  );
}

function EntryRow({ slug, entry, open }: { slug: string; entry: LedgerEntry; open: boolean }) {
  const refresh = useRefreshLedger();
  const [retracting, setRetracting] = useState(false);
  const [reason, setReason] = useState("");
  const act = useMutation({
    mutationFn: (action: "accept" | "reject" | "retract") =>
      action === "retract"
        ? ledgerApi.retract(slug, entry.id, reason.trim())
        : ledgerApi[action](slug, entry.id),
    onSuccess: () => {
      setRetracting(false);
      return refresh();
    },
  });
  const body = bodyText(entry);
  const hidden = entry.retracted || entry.quarantined;
  const proposed = open && DECIDABLE.has(entry.type) && entry.status === "proposed";
  const canRetract = !hidden && entry.type !== "retraction" && entry.type !== "checkpoint";

  return (
    <li className={hidden ? "card stale" : "card"}>
      <div className="card-title">
        <span className="chip chip-ledger">{typeLabel(entry)}</span>
        {entry.subject && <strong className="mono">{entry.subject}: </strong>}
        {entry.summary}
      </div>
      <div className="card-meta">
        #{entry.seq} · {authorLabel(entry)}
        {entry.provenance.model && ` · ${entry.provenance.model}`} · {ago(entry.provenance.time)}{" "}
        ago
        {entry.confidence && ` · confidence ${entry.confidence}`}
        {entry.visibility !== "shared" && <span className="chip chip-stale">{entry.visibility}</span>}
        {entry.retracted && <span className="chip chip-stale">retracted</span>}
        {entry.quarantined && <span className="chip chip-quarantined">quarantined</span>}
      </div>
      {body && (
        <details>
          <summary>Details</summary>
          <pre className="text">{body}</pre>
        </details>
      )}
      <div className="actions">
        {proposed && !hidden && (
          <>
            <button
              type="button"
              className="btn-primary btn-sm"
              disabled={act.isPending}
              onClick={() => act.mutate("accept")}
            >
              Accept
            </button>
            <button
              type="button"
              className="btn-danger btn-sm"
              disabled={act.isPending}
              onClick={() => act.mutate("reject")}
            >
              Reject
            </button>
          </>
        )}
        {canRetract && !retracting && (
          <button type="button" className="btn-ghost btn-sm" onClick={() => setRetracting(true)}>
            Retract
          </button>
        )}
      </div>
      {retracting && (
        <form
          className="row-form"
          onSubmit={(event) => {
            event.preventDefault();
            act.mutate("retract");
          }}
        >
          <input
            aria-label={`Why retract #${entry.seq}`}
            placeholder="Why (kept in the ledger)"
            value={reason}
            maxLength={500}
            onChange={(e) => setReason(e.target.value)}
          />
          <button type="submit" className="btn-danger btn-sm confirm" disabled={act.isPending}>
            Retract #{entry.seq}
          </button>
          <button type="button" className="btn-ghost btn-sm" onClick={() => setRetracting(false)}>
            Cancel
          </button>
        </form>
      )}
      {act.error && <p role="alert">{act.error.message}</p>}
    </li>
  );
}

function AppendForm({ slug }: { slug: string }) {
  const refresh = useRefreshLedger();
  const [type, setType] = useState<LedgerEntryIn["type"]>("finding");
  const [subject, setSubject] = useState("");
  const [summary, setSummary] = useState("");
  const [accepted, setAccepted] = useState(true);
  const decidable = DECIDABLE.has(type);
  const add = useMutation({
    mutationFn: () =>
      ledgerApi.append(slug, {
        id: newUlid(),
        type,
        summary: summary.trim(),
        subject: decidable ? subject.trim() : null,
        // A human's decision may be recorded as accepted at once; an
        // agent's never is (the server forces it to proposed).
        status: decidable ? (accepted ? "accepted" : "proposed") : null,
        visibility: "shared",
      }),
    onSuccess: () => {
      setSummary("");
      setSubject("");
      return refresh();
    },
  });

  return (
    <details className="disclosure">
      <summary>
        <PlusIcon />
        Add an entry
      </summary>
      <form
        className="form-grid"
        onSubmit={(event) => {
          event.preventDefault();
          add.mutate();
        }}
      >
        <label>
          Type
          <select
            value={type}
            onChange={(e) => setType(e.target.value as LedgerEntryIn["type"])}
          >
            {WRITABLE_TYPES.map((t) => (
              <option key={t}>{t}</option>
            ))}
          </select>
        </label>
        {decidable && (
          <label>
            Subject
            <input
              value={subject}
              placeholder="db/pool"
              maxLength={200}
              required
              onChange={(e) => setSubject(e.target.value)}
            />
          </label>
        )}
        <label>
          Summary
          <input
            value={summary}
            maxLength={200}
            required
            onChange={(e) => setSummary(e.target.value)}
          />
        </label>
        {decidable && (
          <label>
            <input
              type="checkbox"
              checked={accepted}
              onChange={(e) => setAccepted(e.target.checked)}
            />{" "}
            Accepted
          </label>
        )}
        <button type="submit" className="btn-primary" disabled={add.isPending}>
          Append
        </button>
      </form>
      {add.error && <p role="alert">{add.error.message}</p>}
    </details>
  );
}
