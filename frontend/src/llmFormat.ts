// Pure formatting for the Audit -> LLM calls tab (tested in llmFormat.test.ts).
// Every function takes what the API sent, which may be null, and answers null
// for "nothing to show" so the view draws one muted dash instead of "null".

import type { LlmCall } from "./api/llm";

// The panel's text is English; en-GB writes "27 Nov, 14:31:07" on a 24-hour clock.
const callTime = (timeZone?: string) =>
  new Intl.DateTimeFormat("en-GB", {
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hourCycle: "h23",
    timeZone,
  });
const localCallTime = callTime();
const count = new Intl.NumberFormat("en-GB");

/**
 * "27 Nov, 14:31:07" in the reader's time zone (seconds, because calls come in
 * bursts). The full ISO stamp goes in the cell's title, so no year is needed.
 */
export function formatCallTime(iso: string, timeZone?: string): string {
  const at = new Date(iso);
  // A malformed stamp must not break the whole table (format() would throw).
  if (Number.isNaN(at.getTime())) return iso;
  return (timeZone ? callTime(timeZone) : localCallTime).format(at);
}

/** "340 ms", "1.2 s", "2 min 5 s". */
export function formatDuration(ms: number | null): string | null {
  if (ms === null) return null;
  const whole = Math.max(0, Math.round(ms));
  if (whole < 1000) return `${whole} ms`;
  const tenths = Math.round(whole / 100);
  if (tenths < 600) return `${(tenths / 10).toFixed(1)} s`;
  const seconds = Math.round(whole / 1000);
  return `${Math.floor(seconds / 60)} min ${seconds % 60} s`;
}

/** "1,200 → 85": tokens in, tokens out. One side unknown reads "—" on that side. */
export function formatTokens(
  call: Pick<LlmCall, "prompt_tokens" | "completion_tokens">,
): string | null {
  const { prompt_tokens: input, completion_tokens: output } = call;
  if (input === null && output === null) return null;
  const side = (n: number | null) => (n === null ? "—" : count.format(n));
  return `${side(input)} → ${side(output)}`;
}

/** The tooltip of the tokens cell: the total the provider reported, when it did. */
export function tokensTitle(call: Pick<LlmCall, "total_tokens">): string | undefined {
  return call.total_tokens === null
    ? undefined
    : `${count.format(call.total_tokens)} tokens in total`;
}

/**
 * The address for an `<a href>`, or null. The URL comes from the server (built
 * from an operator's setting) but is checked here as well: only http(s) may
 * become a link, so a `javascript:` or `data:` value is never clickable.
 */
export function webHref(url: string | null): string | null {
  return url !== null && /^https?:\/\//i.test(url) ? url : null;
}
