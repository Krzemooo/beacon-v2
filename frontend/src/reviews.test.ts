import type { ReviewFile } from "./api/client";
import { commentSide, parsePatch, safeHttpUrl } from "./reviews";

const PATCH = ["@@ -10,3 +10,4 @@ def f():", " keep", "-old", "+new", "+extra", "\\ No newline at end of file"].join("\n");

test("numbers lines from the hunk header", () => {
  const lines = parsePatch(PATCH);
  expect(lines.map((l) => [l.kind, l.oldNo, l.newNo])).toEqual([
    ["hunk", null, null],
    ["context", 10, 10],
    ["del", 11, null],
    ["add", null, 11],
    ["add", null, 12],
    ["note", null, null],
  ]);
  expect(lines[2]?.text).toBe("old");
});

test("a second hunk restarts the numbers", () => {
  const lines = parsePatch("@@ -1 +1 @@\n-a\n+b\n@@ -40,2 +40,2 @@\n x\n-y\n+z");
  expect(lines.filter((l) => l.kind === "context")[0]).toMatchObject({ oldNo: 40, newNo: 40 });
});

test("comment side follows the commentable sets", () => {
  const file = {
    commentable: { LEFT: [11], RIGHT: [10, 11] },
  } as ReviewFile;
  const [, context, del, add, extra] = parsePatch(PATCH);
  expect(commentSide(context!, file)).toEqual({ side: "RIGHT", no: 10 });
  expect(commentSide(del!, file)).toEqual({ side: "LEFT", no: 11 });
  expect(commentSide(add!, file)).toEqual({ side: "RIGHT", no: 11 });
  expect(commentSide(extra!, file)).toBeNull();
});

test("only http(s) links are kept", () => {
  expect(safeHttpUrl("https://github.com/o/r/pull/1")).toBe("https://github.com/o/r/pull/1");
  expect(safeHttpUrl("javascript:alert(1)")).toBeNull();
  expect(safeHttpUrl(null)).toBeNull();
});
