import { afterEach, vi } from "vitest";
import { ApiError } from "./client";
import { parseBlock, postSse, readSse, type SseEvent } from "./sse";

afterEach(() => vi.unstubAllGlobals());

/** A body that arrives in exactly these pieces. */
function streamOf(...pieces: string[]): ReadableStream<Uint8Array> {
  const encoder = new TextEncoder();
  return new ReadableStream({
    start(controller) {
      for (const piece of pieces) controller.enqueue(encoder.encode(piece));
      controller.close();
    },
  });
}

async function collect(body: ReadableStream<Uint8Array>): Promise<SseEvent[]> {
  const events: SseEvent[] = [];
  for await (const event of readSse(body)) events.push(event);
  return events;
}

test("parses event names and JSON data", () => {
  expect(parseBlock('event: delta\ndata: {"text":"hi"}')).toEqual({
    event: "delta",
    data: { text: "hi" },
  });
});

test("joins multi-line data and skips comments", () => {
  expect(parseBlock(": keep-alive\nevent: note\ndata: one\ndata: two")).toEqual({
    event: "note",
    data: "one\ntwo",
  });
  expect(parseBlock("retry: 3000")).toBeNull();
});

test("an event split across reads is parsed once complete", async () => {
  const events = await collect(
    streamOf('event: delta\nda', 'ta: {"text":"Hel', 'lo"}\n', '\nevent: done\ndata: {}\n\n'),
  );
  expect(events).toEqual([
    { event: "delta", data: { text: "Hello" } },
    { event: "done", data: {} },
  ]);
});

test("several events in one read, CRLF line ends, and a last event without a blank line", async () => {
  const events = await collect(
    streamOf('event: a\r\ndata: 1\r\n\r\nevent: b\ndata: 2\n\nevent: c\ndata: "x"'),
  );
  expect(events.map((e) => [e.event, e.data])).toEqual([
    ["a", 1],
    ["b", 2],
    ["c", "x"],
  ]);
});

test("a character split between two reads survives", async () => {
  const bytes = new TextEncoder().encode('event: delta\ndata: {"text":"żółw"}\n\n');
  // One byte into "ż", which is two bytes in UTF-8.
  const cut = new TextEncoder().encode('event: delta\ndata: {"text":"').length + 1;
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      controller.enqueue(bytes.slice(0, cut));
      controller.enqueue(bytes.slice(cut));
      controller.close();
    },
  });
  expect(await collect(body)).toEqual([{ event: "delta", data: { text: "żółw" } }]);
});

test("postSse throws the API's detail for an error status", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(() =>
      Promise.resolve(new Response(JSON.stringify({ detail: "busy" }), { status: 409 })),
    ),
  );
  const run = async () => {
    for await (const _ of postSse("/x", {})) void _;
  };
  await expect(run()).rejects.toEqual(new ApiError(409, "busy"));
});
