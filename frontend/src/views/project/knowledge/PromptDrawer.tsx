import { useMutation } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { kbApi } from "../../../api/kb";
import { XIcon } from "../../../components/icons";

// The server's bounds for a task (backend/src/beacon/board/service.py).
const MAX_TITLE = 200;
const MAX_BRIEF = 6000;

// Starting points for the preview: the small tasks that get delegated.
const EXAMPLES = [
  {
    label: "Unit tests",
    title: "Write unit tests for the importer",
    brief: "Cover the importer with pytest fixtures: the happy path and a malformed input.",
  },
  {
    label: "Refactor",
    title: "Refactor the retry helper",
    brief:
      "Split the retry helper into smaller functions. Keep the behaviour and the public names.",
  },
  {
    label: "Review",
    title: "Review this change",
    brief: "Review the diff for naming, error handling and tests against our conventions.",
  },
] as const;

/**
 * What a delegate would be given for a task, in a panel that slides in from
 * the side. It closes by the Close button, the backdrop or Escape; focus moves
 * into it when it opens (the opener gets it back on close).
 */
export function PromptDrawer({ slug, onClose }: { slug: string; onClose: () => void }) {
  const drawer = useRef<HTMLDivElement>(null);
  useEffect(() => drawer.current?.focus(), []);
  // Escape closes it: a listener on the document, because the keypress goes to
  // whatever has focus.
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => event.key === "Escape" && onClose();
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onClose]);

  return (
    <>
      <button
        type="button"
        className="sheet-backdrop"
        aria-label="Close prompt preview"
        tabIndex={-1}
        onClick={onClose}
      />
      <div
        ref={drawer}
        className="kn-drawer"
        role="dialog"
        aria-modal="true"
        aria-label="Prompt preview"
        tabIndex={-1}
      >
        <div className="bar">
          <h2 className="card-title">Prompt preview</h2>
          <span className="spacer" />
          <button type="button" className="btn-ghost" onClick={onClose}>
            <XIcon />
            Close
          </button>
        </div>
        <PromptForm slug={slug} />
      </div>
    </>
  );
}

function PromptForm({ slug }: { slug: string }) {
  const [title, setTitle] = useState("");
  const [brief, setBrief] = useState("");
  const build = useMutation({
    mutationFn: () => kbApi.previewPrompt(slug, title.trim(), brief.trim()),
  });
  const ready = title.trim() !== "" && brief.trim() !== "";
  const result = build.data;

  return (
    <form
      className="kn-prompt"
      onSubmit={(event) => {
        event.preventDefault();
        build.mutate();
      }}
    >
      <p className="hint">
        What a delegate would be given for a task with this title and brief: the passages Beacon
        finds, inside the prompt as a session receives it. Nothing is assigned or stored.
      </p>
      <div className="row-form">
        <span className="meta">Start from</span>
        {EXAMPLES.map((example) => (
          <button
            key={example.label}
            type="button"
            onClick={() => {
              setTitle(example.title);
              setBrief(example.brief);
            }}
          >
            {example.label}
          </button>
        ))}
      </div>
      <label>
        Title
        <input value={title} maxLength={MAX_TITLE} onChange={(e) => setTitle(e.target.value)} />
      </label>
      <label>
        Brief
        <textarea
          rows={5}
          value={brief}
          maxLength={MAX_BRIEF}
          onChange={(e) => setBrief(e.target.value)}
        />
      </label>
      <button type="submit" className="btn-primary" disabled={!ready || build.isPending}>
        {build.isPending ? "Building…" : "Build prompt"}
      </button>
      {build.error && <p role="alert">{build.error.message}</p>}
      {result && (
        <>
          <h3 className="kicker">Passages found ({result.passages.length})</h3>
          {result.passages.length === 0 ? (
            <p className="empty">
              No passage came back: nothing is embedded yet, the embedder did not answer in time, or
              no shared page is near this task. The delegate gets the brief alone.
            </p>
          ) : (
            <ol className="chunks">
              {result.passages.map((passage, index) => (
                <li key={index}>
                  <span className="meta mono">{passage.path}</span>
                  <pre className="text mono">{passage.text}</pre>
                </li>
              ))}
            </ol>
          )}
          <h3 className="kicker">Prompt</h3>
          <p className="hint">
            {result.prompt.length} of {result.budget} characters. The fence names carry a random id
            in a real prompt.
          </p>
          <pre className="text mono digest" aria-label="Prompt">
            {result.prompt}
          </pre>
        </>
      )}
    </form>
  );
}
