import { sinceIso } from "../../../kb";
import { pageGroups, splitChunk } from "./memory";

test("a chunk's first line is its title, without the project", () => {
  expect(splitChunk("demo > session s1\nuser: hi\nassistant: hello", "demo")).toEqual({
    title: "session s1",
    body: "user: hi\nassistant: hello",
  });
  // Another project's prefix is not this one's: kept as written.
  expect(splitChunk("demo-2 > task (done): x\nBrief: y", "demo")).toEqual({
    title: "demo-2 > task (done): x",
    body: "Brief: y",
  });
  expect(splitChunk("only a header", "demo")).toEqual({
    title: "only a header",
    body: "",
  });
});

test("pages group by folder, named below the folder they all share", () => {
  const groups = pageGroups([
    { path: "projects/demo/00-Canonical/README" },
    { path: "projects/demo/30-Decisions/ADR-001" },
    { path: "projects/demo/00-Canonical/brief" },
    { path: "projects/demo/30-Decisions/old/ADR-000" },
  ]);
  expect(groups.map((g) => [g.folder, g.pages.map((p) => p.path.split("/").at(-1))])).toEqual([
    ["00-Canonical", ["README", "brief"]],
    ["30-Decisions", ["ADR-001"]],
    ["30-Decisions/old", ["ADR-000"]],
  ]);
});

test("pages in one folder, or in none, still get a name", () => {
  expect(pageGroups([{ path: "kb/demo/a" }, { path: "kb/demo/b" }]).map((g) => g.folder)).toEqual([
    "demo",
  ]);
  expect(pageGroups([{ path: "a" }]).map((g) => g.folder)).toEqual(["/"]);
  expect(pageGroups([])).toEqual([]);
});

test("a range starts that long before now; any time has no start", () => {
  const now = Date.parse("2026-12-10T12:00:00Z");
  expect(sinceIso("day", now)).toBe("2026-12-09T12:00:00.000Z");
  expect(sinceIso("week", now)).toBe("2026-12-03T12:00:00.000Z");
  expect(sinceIso("any", now)).toBeNull();
});
