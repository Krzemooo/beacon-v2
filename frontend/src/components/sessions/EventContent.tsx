import { useId, useState } from "react";
import { parseMarkdown, type EventDescription } from "../../eventText";
import { CutMark, Markdown, PathText } from "./EventParts";

/** How many lines of a long command or answer show before "Show N more lines". */
export const CLAMP_LINES = 3;

function moreLabel(hidden: number): string {
  return `Show ${hidden} more ${hidden === 1 ? "line" : "lines"}`;
}

function ShowMoreButton({
  open,
  hidden,
  controls,
  onToggle,
}: {
  open: boolean;
  hidden: number;
  controls: string;
  onToggle: () => void;
}) {
  return (
    <button
      type="button"
      className="btn-link btn-sm step-more"
      aria-expanded={open}
      aria-controls={controls}
      onClick={onToggle}
    >
      {open ? "Show fewer lines" : moreLabel(hidden)}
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
        <ShowMoreButton open={open} hidden={hidden} controls={id} onToggle={() => setOpen(!open)} />
      )}
    </div>
  );
}

/** An answer or a prompt, as formatted markdown, clamped until "Show N more lines". */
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
  const hidden = clamp ? Math.max(0, d.detailLines.length - CLAMP_LINES) : 0;
  const body = (
    <div id={id} className={hidden > 0 && !open ? "prose prose-clamped" : "prose"}>
      <Markdown blocks={parseMarkdown(d.text)} tail={d.truncated ? <CutMark /> : undefined} />
    </div>
  );
  return (
    <div className="step-prose">
      {quote ? <blockquote>{body}</blockquote> : body}
      {hidden > 0 && (
        <ShowMoreButton open={open} hidden={hidden} controls={id} onToggle={() => setOpen(!open)} />
      )}
    </div>
  );
}

/**
 * What one event says, formatted for its kind: a command as `$ command`, a
 * file as muted directory and strong name, a prompt quoted, an answer as
 * markdown, a failure as "failed" and what is known. `clamp` shortens a
 * long text behind a button (a list row); without it the whole text shows.
 * A message the server cut ends in a muted "…".
 */
export function EventContent({
  description: d,
  clamp = true,
}: {
  description: EventDescription;
  clamp?: boolean;
}) {
  return (
    <div className="step-content">
      <Body description={d} clamp={clamp} />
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
