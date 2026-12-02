import { formatCallTime, formatDuration, formatTokens, tokensTitle, webHref } from "./llmFormat";

test.each([
  [null, null],
  [0, "0 ms"],
  [340, "340 ms"],
  [999.4, "999 ms"],
  // 999.6 rounds up to a whole second: never "1000 ms".
  [999.6, "1.0 s"],
  [1234, "1.2 s"],
  [12_000, "12.0 s"],
  [59_960, "1 min 0 s"],
  [125_000, "2 min 5 s"],
  [-5, "0 ms"],
])("a duration of %s reads %s", (ms, text) => {
  expect(formatDuration(ms)).toBe(text);
});

test.each([
  [{ prompt_tokens: 1200, completion_tokens: 85 }, "1,200 → 85"],
  [{ prompt_tokens: 0, completion_tokens: 0 }, "0 → 0"],
  [{ prompt_tokens: null, completion_tokens: 85 }, "— → 85"],
  [{ prompt_tokens: 12, completion_tokens: null }, "12 → —"],
  [{ prompt_tokens: null, completion_tokens: null }, null],
])("tokens %j read %s", (tokens, text) => {
  expect(formatTokens(tokens)).toBe(text);
});

test("the total is a tooltip only when the provider reported it", () => {
  expect(tokensTitle({ total_tokens: 1285 })).toBe("1,285 tokens in total");
  expect(tokensTitle({ total_tokens: null })).toBeUndefined();
});

test("a call time reads day, month and the clock with seconds, in the given zone", () => {
  expect(formatCallTime("2026-11-27T14:31:07Z", "UTC")).toMatch(/^27 Nov,? 14:31:07$/);
  expect(formatCallTime("2026-11-27T23:59:59Z", "Asia/Tokyo")).toMatch(/^28 Nov,? 08:59:59$/);
});

test("a malformed time is shown as it came instead of breaking the table", () => {
  expect(formatCallTime("not a time")).toBe("not a time");
});

test.each([
  ["https://phoenix.example.test/projects/1", "https://phoenix.example.test/projects/1"],
  ["http://phoenix.example.test", "http://phoenix.example.test"],
  ["HTTPS://phoenix.example.test", "HTTPS://phoenix.example.test"],
  [null, null],
  ["", null],
  ["javascript:alert(1)", null],
  [" javascript:alert(1)", null],
  ["data:text/html,<b>x</b>", null],
  ["//phoenix.example.test", null],
  ["/relative/path", null],
  ["ftp://phoenix.example.test", null],
  ["java\nscript:alert(1)", null],
  ["x https://phoenix.example.test", null],
])("only an http(s) address becomes a link: %s", (url, href) => {
  expect(webHref(url)).toBe(href);
});
