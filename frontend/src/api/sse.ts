import { ApiError } from "./client";

/** One Server-Sent Event: its `event:` name and its parsed `data:`. */
export type SseEvent = { event: string; data: unknown };

/**
 * One SSE block (the lines between two blank lines) as an event, or null for
 * a block without data (a comment or a `retry:` line).
 *
 * Several `data:` lines are one value joined with newlines (the SSE rule);
 * a value that is not JSON is passed on as text.
 */
export function parseBlock(block: string): SseEvent | null {
  let event = "message";
  const data: string[] = [];
  for (const line of block.split("\n")) {
    if (line === "" || line.startsWith(":")) continue;
    const colon = line.indexOf(":");
    const field = colon < 0 ? line : line.slice(0, colon);
    let value = colon < 0 ? "" : line.slice(colon + 1);
    if (value.startsWith(" ")) value = value.slice(1);
    if (field === "event") event = value;
    else if (field === "data") data.push(value);
  }
  if (data.length === 0) return null;
  const text = data.join("\n");
  try {
    return { event, data: JSON.parse(text) as unknown };
  } catch {
    return { event, data: text };
  }
}

/**
 * The events of a streamed response body, as they arrive.
 *
 * The network cuts the stream wherever it likes: one read can end in the
 * middle of an event, or carry three. So bytes are decoded into a buffer and
 * only complete blocks (ending in a blank line) are parsed; the rest waits
 * for the next read.
 */
export async function* readSse(body: ReadableStream<Uint8Array>): AsyncGenerator<SseEvent> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      // `stream: true` keeps a multi-byte character split across two reads.
      buffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, "\n");
      let end = buffer.indexOf("\n\n");
      while (end >= 0) {
        const parsed = parseBlock(buffer.slice(0, end));
        buffer = buffer.slice(end + 2);
        if (parsed) yield parsed;
        end = buffer.indexOf("\n\n");
      }
    }
    const last = parseBlock((buffer + decoder.decode()).replace(/\r\n/g, "\n"));
    if (last) yield last;
  } finally {
    reader.releaseLock();
  }
}

/**
 * POST JSON and read the answer as SSE. `EventSource` cannot send a POST
 * (or a body), so this is `fetch` plus `readSse`. An error status throws
 * `ApiError` before any event, like every other request.
 */
export async function* postSse(
  path: string,
  body: unknown,
  signal?: AbortSignal,
): AsyncGenerator<SseEvent> {
  const response = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
    body: JSON.stringify(body),
    signal,
  });
  if (!response.ok) {
    let detail = `HTTP ${response.status}`;
    try {
      const parsed = (await response.json()) as { detail?: unknown };
      if (typeof parsed.detail === "string") detail = parsed.detail;
    } catch {
      // not JSON: keep the status line
    }
    throw new ApiError(response.status, detail);
  }
  if (!response.body) return;
  yield* readSse(response.body);
}
