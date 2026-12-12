import { useEffect, useState } from "react";
import { CheckIcon, CopyIcon } from "./icons";

/** How long the "Copied" note stays after a copy. */
const COPIED_MS = 2_000;

type CopyState = "idle" | "copied" | "failed";

/**
 * Copies `value` (an ID, a path) to the clipboard, so it can be pasted into an
 * agent's chat or a terminal instead of being picked out of the address bar.
 *
 * The button's name is `text` plus `what` ("Copy" + "session ID"); `what` is
 * read by a screen reader only, because the value itself sits next to the
 * button. The name never changes: the result is a separate status line, so a
 * screen reader announces it and a test finds the button by one name.
 *
 * The Clipboard API exists only on https or localhost, and a browser may
 * refuse it: then the button says so and shows the value, selected with one
 * click, to copy by hand.
 */
export function CopyButton({
  value,
  what,
  text = "Copy",
}: {
  value: string;
  what: string;
  text?: string;
}) {
  const [state, setState] = useState<CopyState>("idle");

  // "Copied" is a moment, not a state of the page: the timer takes it away.
  useEffect(() => {
    if (state !== "copied") return;
    const timer = window.setTimeout(() => setState("idle"), COPIED_MS);
    return () => window.clearTimeout(timer);
  }, [state]);

  async function copy() {
    try {
      // Outside a secure context `navigator.clipboard` is undefined and this
      // line throws: the same outcome as a refusal.
      await navigator.clipboard.writeText(value);
      setState("copied");
    } catch {
      setState("failed");
    }
  }

  return (
    <span className="copy">
      <button type="button" className="btn-ghost btn-sm btn-copy" onClick={() => void copy()}>
        <CopyIcon />
        {text}
        <span className="visually-hidden"> {what}</span>
      </button>
      {/* Always in the page, so the screen reader announces the text when it appears. */}
      <span role="status" className="copy-note">
        {state === "copied" && (
          <>
            <CheckIcon />
            Copied
          </>
        )}
      </span>
      {state === "failed" && (
        <span role="alert" className="copy-failed">
          The browser blocked the clipboard. Copy it by hand: <code className="copy-value">{value}</code>
        </span>
      )}
    </span>
  );
}

/**
 * An ID in full with its copy button and a small label ("SESSION ID"), for the
 * head of the page the ID belongs to.
 */
export function IdLine({ label, value }: { label: string; value: string }) {
  return (
    <div className="id-line">
      <span className="kicker">{label}</span>
      <code className="copy-value">{value}</code>
      <CopyButton value={value} what={label.charAt(0).toLowerCase() + label.slice(1)} />
    </div>
  );
}
