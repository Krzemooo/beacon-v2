import { useId, useState } from "react";
import { parseMarkdown, type EventDescription, type StepError } from "../../eventText";
import { CutMark, Markdown, PathText } from "./EventParts";

/** How many lines of a long command show before "Show N more lines". */
export const CLAMP_LINES = 3;

/**
 * A prompt or an answer shows this many lines (about; the CSS clamps by
 * height, because a paragraph wraps) before "Show more". A text longer than
 * PROSE_CLAMP_CHARS is clamped even with few lines: one long paragraph is one line here.
 */
export const PROSE_CLAMP_LINES = 12;
const PROSE_CLAMP_CHARS = 1200;

function moreLabel(hidden: number): string {
  return `Show ${hidden} more ${hidden === 1 ? "line" : "lines"}`;
}

function ShowMoreButton({
  open,
  controls,
  onToggle,
  label,
  openLabel,
}: {
  open: boolean;
  controls: string;
  onToggle: () => void;
  label: string;
  openLabel: string;
}) {
  return (
    <button
      type="button"
      className="btn-link btn-sm step-more"
      aria-expanded={open}
      aria-controls={controls}
      onClick={onToggle}
    >
      {open ? openLabel : label}
    </button>
  );
}

/** A shell command: `$ command`, the first lines only until "Show N more lines" opens it all. */
function Command({ description: d, clamp }: { description: EventDescription; clamp: boolean }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  const hidden = clamp ? Math.max(0, d.detailLines.length - CLAMP_LINES) : 0;
  const where = d.where && <span className="meta step-where">in {d.where}</span>;
  // The cut mark belongs after the command's last line, so only where that line shows.
  const cut = d.truncated && (open || hidden === 0) && <CutMark />;
  const prompt = (
    <span className="cmd-prompt" aria-hidden="true">
      {"$ "}
    </span>
  );
  return (
    <div className="step-cmd">
      {where}
      {open || !clamp ? (
        // The whole command in a box that scrolls, so a long script does not push the list around.
        <pre id={id} className="cmd-full mono">
          {prompt}
          {d.detailLines.join("\n")}
          {cut}
        </pre>
      ) : (
        <div id={id} className="cmd mono">
          {prompt}
          {d.detailLines.slice(0, CLAMP_LINES).join("\n")}
          {cut}
        </div>
      )}
      {hidden > 0 && (
        <ShowMoreButton
          open={open}
          controls={id}
          onToggle={() => setOpen(!open)}
          label={moreLabel(hidden)}
          openLabel="Show fewer lines"
        />
      )}
    </div>
  );
}

/**
 * What a failed call reported, under the call itself. It is the tool's own
 * output, so it is text only: shown in a wrapping box, the first lines until
 * "Show N more lines" opens the rest. A call that sent no text says so.
 */
function ErrorText({ error, clamp }: { error: StepError; clamp: boolean }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  const failed = <strong className="danger">failed</strong>;
  if (error.detailLines.length === 0) {
    return (
      <p className="step-line">
        {failed} <span className="meta">no details reported</span>
      </p>
    );
  }
  const hidden = clamp ? Math.max(0, error.detailLines.length - CLAMP_LINES) : 0;
  const cut = error.truncated && (open || hidden === 0) && <CutMark />;
  return (
    <div className="step-cmd">
      <p className="step-line">{failed}</p>
      {open || !clamp ? (
        <pre id={id} className="cmd-full mono">
          {error.detailLines.join("\n")}
          {cut}
        </pre>
      ) : (
        <div id={id} className="cmd mono">
          {error.detailLines.slice(0, CLAMP_LINES).join("\n")}
          {cut}
        </div>
      )}
      {hidden > 0 && (
        <ShowMoreButton
          open={open}
          controls={id}
          onToggle={() => setOpen(!open)}
          label={moreLabel(hidden)}
          openLabel="Show fewer lines"
        />
      )}
    </div>
  );
}

/** An answer or a prompt, as formatted markdown, clamped until "Show more". */
function Prose({
  description: d,
  quote,
  clamp,
}: {
  description: EventDescription;
  quote: boolean;
  clamp: boolean;
}) {
  const [open, setOpen] = useState(false);
  const id = useId();
  if (d.text === "") return null;
  const long = d.detailLines.length > PROSE_CLAMP_LINES || d.text.length > PROSE_CLAMP_CHARS;
  const clamped = clamp && long;
  const body = (
    <div id={id} className={clamped && !open ? "prose prose-clamped" : "prose"}>
      <Markdown blocks={parseMarkdown(d.text)} tail={d.truncated ? <CutMark /> : undefined} />
    </div>
  );
  return (
    <div className="step-prose">
      {quote ? <blockquote>{body}</blockquote> : body}
      {clamped && (
        <ShowMoreButton
          open={open}
          controls={id}
          onToggle={() => setOpen(!open)}
          label="Show more"
          openLabel="Show less"
        />
      )}
    </div>
  );
}

/**
 * What one event says, formatted for its kind: a command as `$ command`, a
 * file as muted directory and strong name, a prompt quoted, an answer as
 * markdown, a failure as "failed" and what is known. `clamp` shortens a
 * long text behind a button (a list row); without it the whole text shows.
 * A message that was cut ends in a muted "…".
 */
export function EventContent({
  description: d,
  error = null,
  clamp = true,
}: {
  description: EventDescription;
  /** The error text of a failed call, shown under it; null for a step that has none. */
  error?: StepError | null;
  clamp?: boolean;
}) {
  return (
    <div className="step-content">
      <Body description={d} clamp={clamp} />
      {error && <ErrorText error={error} clamp={clamp} />}
    </div>
  );
}

function Body({ description: d, clamp }: { description: EventDescription; clamp: boolean }) {
  switch (d.kind) {
    case "command":
      return <Command description={d} clamp={clamp} />;
    case "prompt":
      return <Prose description={d} quote clamp={clamp} />;
    case "finished":
      return <Prose description={d} quote={false} clamp={clamp} />;
    case "failed":
      return (
        <p className="step-line">
          <strong className="danger">failed</strong>{" "}
          {d.path ? <PathText path={d.path} /> : <span className={d.mono ? "mono" : "meta"}>{d.summary}</span>}
          {d.truncated && <CutMark />}
        </p>
      );
    default:
      if (d.path) {
        return (
          <p className="step-line">
            <PathText path={d.path} />
            {d.truncated && <CutMark />}
          </p>
        );
      }
      if (d.summary === "") return null;
      return (
        <p className={d.mono ? "step-line mono" : "step-line"}>
          {d.summary}
          {d.truncated && <CutMark />}
        </p>
      );
  }
}
