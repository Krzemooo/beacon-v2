import { hasPending, isLongReply, replyLength } from "./sessionMessages";
import { sessionMessage } from "./test/fakes";

test("a reply's length counts characters the way the server does, not UTF-16 units", () => {
  expect(replyLength("abc")).toBe(3);
  expect(replyLength("😀😀")).toBe(2);
  expect(replyLength("")).toBe(0);
});

test("only a pending reply keeps the list refreshing", () => {
  expect(hasPending(undefined)).toBe(false);
  expect(hasPending([])).toBe(false);
  expect(
    hasPending([sessionMessage({ status: "delivered" }), sessionMessage({ status: "expired" })]),
  ).toBe(false);
  expect(hasPending([sessionMessage({ status: "delivered" }), sessionMessage()])).toBe(true);
});

test.each([
  ["a short line", false],
  ["x".repeat(241), true],
  ["1\n2\n3\n4", false],
  ["1\n2\n3\n4\n5", true],
])("a reply of %j needs Show more: %s", (text, long) => {
  expect(isLongReply(text)).toBe(long);
});
