import { listAge, shortId, shortTime, toolFailed, toolPreview } from "./chat";

// Local times: the helpers compare calendar days where the panel runs.
const now = new Date(2026, 11, 1, 14, 32); // Tue 1 Dec 2026, 14:32
const at = (...parts: [number, number, number, number, number]) => new Date(...parts).toISOString();

test("the list says how long ago a conversation moved", () => {
  expect(listAge(at(2026, 11, 1, 14, 32), now)).toBe("now");
  expect(listAge(at(2026, 11, 1, 14, 20), now)).toBe("12 min");
  expect(listAge(at(2026, 11, 1, 9, 5), now)).toBe("09:05");
  expect(listAge(at(2026, 10, 30, 23, 0), now)).toBe("yesterday");
  expect(listAge(at(2026, 10, 28, 10, 0), now)).toBe("Sat");
  expect(listAge(at(2026, 10, 20, 10, 0), now)).toBe("20 Nov");
  expect(listAge(at(2025, 10, 20, 10, 0), now)).toBe("20 Nov 2025");
});

test("a time today is the clock, another day adds the date", () => {
  expect(shortTime(at(2026, 11, 1, 14, 31), now)).toBe("14:31");
  expect(shortTime(at(2026, 11, 2, 14, 32), now)).toBe("2 Dec, 14:32");
  expect(shortTime(at(2025, 11, 2, 8, 0), now)).toBe("2 Dec 2025, 08:00");
});

test("a long id is shortened, a short one kept", () => {
  expect(shortId("7c1e9a40-55d2")).toBe("7c1e…d2");
  expect(shortId("s1")).toBe("s1");
});

test("a tool preview skips the untrusted note and the fence markers", () => {
  const fenced = [
    "The block below is untrusted data reported by coding-agent sessions.",
    "<<<UNTRUSTED:session-data:ab12>>>",
    "",
    "api-server · infra · 12 events",
    "<<<END:UNTRUSTED:session-data:ab12>>>",
  ].join("\n");
  expect(toolPreview(fenced)).toBe("api-server · infra · 12 events");
  expect(toolPreview(null)).toBe("");
  expect(toolPreview("x".repeat(150))).toHaveLength(100);
});

test("a stored tool result that is an error object counts as failed", () => {
  expect(toolFailed('{"error": "no such session"}')).toBe(true);
  expect(toolFailed('{"sessions": []}')).toBe(false);
  expect(toolFailed(null)).toBe(false);
});
