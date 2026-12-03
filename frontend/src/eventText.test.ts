import type { SessionEvent } from "./api/client";
import {
  cleanCommand,
  collapseToolPairs,
  CUT_MARK,
  describeEvent,
  describeStep,
  isTurnHook,
  parseMarkdown,
  plainLines,
  shortenPath,
} from "./eventText";

const CWD = "/home/user/project";

function describe_(hook: string | null, message: string | null, status: SessionEvent["status"] = "working") {
  return describeEvent({ hook_event_name: hook, status, message }, { cwd: CWD });
}

function ev(id: string, hook: string, message: string | null, overrides: Partial<SessionEvent> = {}): SessionEvent {
  return {
    event_id: id,
    hook_event_name: hook,
    message,
    status: "working",
    event_at: "2026-11-21T12:00:00Z",
    received_at: "2026-11-21T12:00:00Z",
    ...overrides,
  };
}

// A list that starts with a prompt holds every run whole; one that starts with a tool call may
// have lost the call a failure belongs to (the API sends only the newest events).
const START = ev("start", "UserPromptSubmit", "go");

// --- kinds -----------------------------------------------------------------------

test.each([
  ["a shell command", "PreToolUse", "Bash: ls -la", "command", "Bash"],
  ["a file read", "PostToolUse", "Read: /home/user/project/src/app.ts", "file", "Read"],
  ["a file edit", "PreToolUse", "Edit: src/app.ts", "file", "Edit"],
  ["a file write", "PreToolUse", "Write: /etc/hosts", "file", "Write"],
  ["a notebook edit", "PreToolUse", "NotebookEdit: /home/user/project/n.ipynb", "file", "NotebookEdit"],
  ["a grep", "PreToolUse", "Grep: TODO\\(", "search", "Grep"],
  ["a glob", "PreToolUse", "Glob: **/*.tsx", "search", "Glob"],
  ["a web fetch", "PreToolUse", "WebFetch: https://example.com/docs", "web", "WebFetch"],
  ["a subagent task", "PreToolUse", "Task: Explore the billing module", "agent", "Task"],
  ["a skill with no argument", "PreToolUse", "Skill", "skill", "Skill"],
  ["a tool search", "PreToolUse", "ToolSearch: select:Read,Edit", "tool", "ToolSearch"],
  ["a tool nobody listed", "PreToolUse", "FancyNewTool: x", "tool", "FancyNewTool"],
] as const)("%s is a %s call of %s", (_name, hook, message, kind, tool) => {
  expect(describe_(hook, message)).toMatchObject({ kind, tool, label: tool });
});

test("a prompt, an answer, a notice, a start and an end each have a kind of their own", () => {
  expect(describe_("UserPromptSubmit", "Fix the flaky test")).toMatchObject({
    kind: "prompt",
    summary: "Fix the flaky test",
  });
  expect(describe_("Stop", "All **done**.", "idle")).toMatchObject({ kind: "finished", summary: "All done." });
  expect(describe_("Notification", "Claude is waiting for your input", "waiting")).toMatchObject({
    kind: "notice",
    summary: "Claude is waiting for your input",
  });
  expect(describe_("SessionStart", "")).toMatchObject({ kind: "start", summary: "Session started" });
  expect(describe_("SessionEnd", null, "done")).toMatchObject({ kind: "end", summary: "Session ended" });
  expect(describe_("SessionEnd", "logout", "done")).toMatchObject({ kind: "end", summary: "logout" });
});

test("only the prompt and the final answer hooks are turns, not a subagent's answer or a tool call", () => {
  expect(isTurnHook("UserPromptSubmit")).toBe(true);
  expect(isTurnHook("Stop")).toBe(true);
  expect(isTurnHook("SubagentStop")).toBe(false);
  expect(isTurnHook("PreToolUse")).toBe(false);
  expect(isTurnHook("Notification")).toBe(false);
  expect(isTurnHook(null)).toBe(false);
});

test("a hook the panel does not know is shown by its name and never crashes", () => {
  expect(describe_("PreCompact", "")).toMatchObject({ kind: "other", label: "PreCompact", summary: "" });
  expect(describe_("SubagentStop", "Subagent finished the search")).toMatchObject({
    kind: "finished",
    label: "Subagent finished",
  });
  expect(describe_(null, null, "working")).toMatchObject({ kind: "other", summary: "" });
});

test("without a hook name the kind is guessed from the text and the status", () => {
  expect(describe_(null, "Bash: ls")).toMatchObject({ kind: "command" });
  expect(describe_(null, "Claude needs your permission", "waiting")).toMatchObject({ kind: "notice" });
  expect(describe_(null, "All done here.", "idle")).toMatchObject({ kind: "finished" });
  expect(describe_(null, "rate_limit", "error")).toMatchObject({ kind: "failed" });
  // A prompt that merely starts like a tool is not a tool.
  expect(describe_(null, "Note: the cache is cold")).toMatchObject({ kind: "other", summary: "Note: the cache is cold" });
});

test("a failed tool with no text says so; one with text keeps it", () => {
  expect(describe_("PostToolUseFailure", "Bash: {}", "error")).toMatchObject({
    kind: "failed",
    tool: "Bash",
    label: "Bash",
    summary: "no details reported",
    mono: false,
  });
  expect(describe_(null, "Bash: {}", "error")).toMatchObject({ kind: "failed", summary: "no details reported" });
  expect(describe_("PostToolUseFailure", "Bash", "error")).toMatchObject({ summary: "no details reported" });
  expect(describe_("PostToolUseFailure", "Bash: Exit code 1", "error")).toMatchObject({
    kind: "failed",
    summary: "Exit code 1",
  });
});

test("a message that ends in the cut mark was cut, and the mark is taken off the text", () => {
  const prompt = describe_("UserPromptSubmit", `${"x".repeat(50)}${CUT_MARK}`);
  expect(prompt.truncated).toBe(true);
  expect(prompt.text).toBe("x".repeat(50));
  expect(prompt.summary).toBe("x".repeat(50));

  const command = describe_("PreToolUse", `Bash: ${"a".repeat(50)}${CUT_MARK}`);
  expect(command.truncated).toBe(true);
  expect(command.detailLines).toEqual(["a".repeat(50)]);

  const answer = describe_("Stop", `Done.\n\n- one\n- two${CUT_MARK}`, "idle");
  expect(answer.truncated).toBe(true);
  expect(answer.detailLines).toEqual(["Done.", "one", "two"]);
});

test("a long message without the mark is not cut, whatever its length", () => {
  expect(describe_("UserPromptSubmit", "x".repeat(200)).truncated).toBe(false);
  expect(describe_("UserPromptSubmit", "x".repeat(2000)).truncated).toBe(false);
  expect(describe_("PreToolUse", `Bash: ${"a".repeat(200)}`).truncated).toBe(false);
  expect(describe_("Stop", "y".repeat(8000), "idle").truncated).toBe(false);
});

test("an ellipsis in the middle of a message is not a cut", () => {
  expect(describe_("UserPromptSubmit", `wait${CUT_MARK} what`).truncated).toBe(false);
});

// --- Bash cleanup ----------------------------------------------------------------------

test.each([
  ["a leading set -euo pipefail line", "set -euo pipefail\nuv run pytest -q", "uv run pytest -q", null],
  ["a leading set -e", "set -e\nmake build", "make build", null],
  ["set -o pipefail with a semicolon", "set -o pipefail; make", "make", null],
  ["cd into the cwd with &&", `cd ${CWD} && npm test`, "npm test", null],
  ["cd into the cwd with a semicolon", `cd ${CWD}; npm test`, "npm test", null],
  ["cd into the cwd on its own line", `cd ${CWD}\nnpm test`, "npm test", null],
  ["cd into a quoted cwd", `cd "${CWD}" && npm test`, "npm test", null],
  ["cd into a folder inside the cwd", `cd ${CWD}/web/app && npm test`, "npm test", "web/app"],
  ["set -e and then cd", `set -euo pipefail\ncd ${CWD} && git status`, "git status", null],
  ["cd and then set -e", `cd ${CWD} && set -e\ngit status`, "git status", null],
] as const)("a command with %s is cleaned", (_name, command, expected, where) => {
  expect(cleanCommand(command, CWD)).toEqual({ command: expected, where });
});

test("a cd into another directory is kept, as is a cd relative to somewhere unknown", () => {
  expect(cleanCommand("cd /srv/other && make", CWD).command).toBe("cd /srv/other && make");
  expect(cleanCommand(`cd ${CWD}-old && make`, CWD).command).toBe(`cd ${CWD}-old && make`);
  expect(cleanCommand("cd web && make", CWD).command).toBe("cd web && make");
  // Without a cwd there is nothing to compare with.
  expect(cleanCommand(`cd ${CWD} && make`, null).command).toBe(`cd ${CWD} && make`);
});

test("a command that would be left with nothing keeps its original text", () => {
  expect(cleanCommand("set -euo pipefail", CWD).command).toBe("set -euo pipefail");
  expect(describe_("PreToolUse", "Bash: set -e").summary).toBe("set -e");
});

test("the cwd prefix of a path inside a command becomes ./ and nothing is reordered", () => {
  const cleaned = cleanCommand(`grep -rn "todo" ${CWD}/src ${CWD}/tests | wc -l`, CWD).command;
  expect(cleaned).toBe('grep -rn "todo" ./src ./tests | wc -l');
  // A different directory that merely starts with the same letters is not the cwd.
  expect(cleanCommand(`ls ${CWD}-old/src`, CWD).command).toBe(`ls ${CWD}-old/src`);
});

test("a very long absolute path is shortened in the middle, a short one is not", () => {
  const long = "/var/lib/build-box/cache/deep/inside/artifacts/output/report.json";
  expect(cleanCommand(`cat ${long}`, CWD).command).toBe("cat /var/lib/\u2026/output/report.json");
  expect(cleanCommand("cat /etc/nginx/nginx.conf", CWD).command).toBe("cat /etc/nginx/nginx.conf");
  expect(cleanCommand("curl https://example.com/a/b/c/d/e/f/g/h/i/j/k/l/m", CWD).command).toContain(
    "https://example.com/a/b/c/d/e/f/g/h/i/j/k/l/m",
  );
  expect(shortenPath("/a/b/c/d/e/file", 5)).toBe("/a/b/\u2026/e/file");
  expect(shortenPath("/a/b/file", 5)).toBe("/a/b/file");
});

test("a command's description carries the clean lines, where it ran and mono", () => {
  const described = describe_(
    "PreToolUse",
    `Bash: set -euo pipefail\ncd ${CWD}/web && npm ci\nnpm run build`,
  );
  expect(described).toMatchObject({
    kind: "command",
    where: "web",
    mono: true,
    summary: "npm ci \u21b5 npm run build",
    detailLines: ["npm ci", "npm run build"],
  });
});

// --- file tools ------------------------------------------------------------------------------

test("a file inside the cwd is shown relative, split into directory and name", () => {
  const described = describe_("PreToolUse", `Read: ${CWD}/src/components/App.tsx`);
  expect(described.path).toEqual({ dir: "src/components/", name: "App.tsx" });
  expect(described.summary).toBe("src/components/App.tsx");
  expect(describe_("PreToolUse", `Edit: ${CWD}/README.md`).path).toEqual({ dir: "", name: "README.md" });
});

test("a file outside the cwd keeps its absolute directory", () => {
  expect(describe_("PreToolUse", "Write: /etc/nginx/nginx.conf").path).toEqual({
    dir: "/etc/nginx/",
    name: "nginx.conf",
  });
  expect(describe_("PreToolUse", "Read: /home/user/projectile/x.ts").path).toEqual({
    dir: "/home/user/projectile/",
    name: "x.ts",
  });
});

test("a very deep directory is shortened but the name never is", () => {
  const dir = "/srv/data/build-box/releases/2026/11/21/artifacts/frontend/assets/vendor/";
  const described = describe_("PreToolUse", `Read: ${dir}chunk-1a2b3c.js`);
  expect(described.path?.name).toBe("chunk-1a2b3c.js");
  expect(described.path?.dir).toBe("/srv/data/\u2026/assets/vendor/");
});

test("a file tool with no path has none", () => {
  expect(describe_("PreToolUse", "Read")).toMatchObject({ kind: "file", path: null, summary: "" });
});

// --- MCP -------------------------------------------------------------------------------------------

test("an MCP tool is split into its server and its own name", () => {
  expect(describe_("PreToolUse", "mcp__beacon__beacon_whoami")).toMatchObject({
    kind: "mcp",
    server: "beacon",
    tool: "beacon_whoami",
    label: "MCP",
    summary: "beacon \u00b7 beacon_whoami",
  });
  expect(describe_("PreToolUse", "mcp__docs__search: caching")).toMatchObject({
    server: "docs",
    tool: "search",
    summary: "docs \u00b7 search caching",
  });
  expect(describe_(null, "mcp__docs__search: caching")).toMatchObject({ kind: "mcp", server: "docs" });
});

// --- markdown ------------------------------------------------------------------------------------------

test("bold, code and links become tokens, and a link keeps only its text", () => {
  expect(parseMarkdown("Run **`make`** then `ls` and [the docs](javascript:void) now")).toEqual([
    {
      kind: "paragraph",
      inlines: [
        { kind: "text", text: "Run " },
        { kind: "bold", children: [{ kind: "code", text: "make" }] },
        { kind: "text", text: " then " },
        { kind: "code", text: "ls" },
        { kind: "text", text: " and the docs now" },
      ],
    },
  ]);
});

test("markup in a message stays literal text", () => {
  expect(parseMarkdown("<b>x</b> and <img src=x onerror=alert(1)>")).toEqual([
    {
      kind: "paragraph",
      inlines: [{ kind: "text", text: "<b>x</b> and <img src=x onerror=alert(1)>" }],
    },
  ]);
  expect(describe_("Stop", "<b>x</b> done", "idle").summary).toBe("<b>x</b> done");
});

test("what the parser does not recognise stays plain text", () => {
  const plain = (text: string) => plainLines(parseMarkdown(text)).join("|");
  expect(plain("2 ** 3 and a*b*c")).toBe("2 ** 3 and a*b*c");
  expect(plain("an **unclosed bold")).toBe("an **unclosed bold");
  expect(plain("#1 priority")).toBe("#1 priority");
  expect(plain("a | b in the middle")).toBe("a | b in the middle");
});

test("a page that wants headings gets them with their level; the plain text has no hashes", () => {
  const blocks = parseMarkdown("# Title\n\n### Deeper **x**", { headings: true });

  expect(blocks).toEqual([
    { kind: "heading", level: 1, inlines: [{ kind: "text", text: "Title" }] },
    {
      kind: "heading",
      level: 3,
      inlines: [
        { kind: "text", text: "Deeper " },
        { kind: "bold", children: [{ kind: "text", text: "x" }] },
      ],
    },
  ]);
  expect(plainLines(blocks)).toEqual(["Title", "Deeper x"]);
});

test("bold inside a heading is bold in both forms, never literal asterisks", () => {
  const line = "### \u2705 **Rules** of work";
  const asHeading = parseMarkdown(line, { headings: true });
  expect(plainLines(asHeading)).toEqual(["\u2705 Rules of work"]);
  const asParagraph = parseMarkdown(line);
  expect(plainLines(asParagraph)).toEqual(["\u2705 Rules of work"]);
  expect(JSON.stringify(asParagraph)).not.toContain("**");
});

test("paragraphs, headings, lists and a fence become blocks", () => {
  expect(parseMarkdown("# Title\n\nFirst\nsecond line\n\n- one\n- **two**\n\n1. a\n2. b")).toEqual([
    { kind: "paragraph", inlines: [{ kind: "bold", children: [{ kind: "text", text: "Title" }] }] },
    { kind: "paragraph", inlines: [{ kind: "text", text: "First\nsecond line" }] },
    {
      kind: "list",
      ordered: false,
      items: [[{ kind: "text", text: "one" }], [{ kind: "bold", children: [{ kind: "text", text: "two" }] }]],
    },
    { kind: "list", ordered: true, items: [[{ kind: "text", text: "a" }], [{ kind: "text", text: "b" }]] },
  ]);
  // An unclosed fence (the server's cut) runs to the end.
  expect(parseMarkdown("```\nls -la\ncd ..")).toEqual([{ kind: "pre", text: "ls -la\ncd .." }]);
});

test("a pipe table with a separator row is a table and the separator is dropped", () => {
  const [table] = parseMarkdown("| Co | Wynik |\n|---|---|\n| a | **b** |\n| c | d |");
  expect(table).toMatchObject({ kind: "table" });
  expect(plainLines([table])).toEqual(["Co \u00b7 Wynik", "a \u00b7 b", "c \u00b7 d"]);
});

test("a table cut mid-row is still a table; one cut before its separator is lines of cell \u00b7 cell", () => {
  const cut = parseMarkdown("| Co | Wynik |\n|---|---|\n| a | b |\n| c | d");
  expect(cut[0]).toMatchObject({ kind: "table" });
  expect(plainLines(cut)).toEqual(["Co \u00b7 Wynik", "a \u00b7 b", "c \u00b7 d"]);

  const early = parseMarkdown("| Co | Wyn");
  expect(early).toHaveLength(1);
  expect(early[0]).toMatchObject({ kind: "paragraph" });
  expect(plainLines(early)).toEqual(["Co \u00b7 Wyn"]);

  expect(plainLines(parseMarkdown("| Co | Wynik |\n|---"))).toEqual(["Co \u00b7 Wynik"]);
});

test("an answer is described as plain text with no markdown left in it", () => {
  const described = describe_(
    "Stop",
    "**Wynik:** zrobione `ok`\n\n| Co | Wynik |\n|---|---|\n| a | b |",
    "idle",
  );
  expect(described.kind).toBe("finished");
  expect(described.summary).toBe("Wynik: zrobione ok \u21b5 Co \u00b7 Wynik \u21b5 a \u00b7 b");
  expect(described.detailLines).toEqual(["Wynik: zrobione ok", "Co \u00b7 Wynik", "a \u00b7 b"]);
  expect(described.summary).not.toMatch(/[*`|]/);
});

// --- steps -----------------------------------------------------------------------------------------------

test("a Pre and its Post are one done step with both ids and the newer time", () => {
  const steps = collapseToolPairs([
    ev("post", "PostToolUse", "Bash: ls", { received_at: "2026-11-21T12:00:05Z" }),
    ev("pre", "PreToolUse", "Bash: ls", { received_at: "2026-11-21T12:00:01Z" }),
  ]);
  expect(steps).toHaveLength(1);
  expect(steps[0]).toMatchObject({
    event_id: "post",
    eventIds: ["post", "pre"],
    state: "done",
    received_at: "2026-11-21T12:00:05Z",
  });
});

test("a Pre with nothing newer is running; once something else followed it is over", () => {
  const running = collapseToolPairs([ev("pre", "PreToolUse", "Bash: sleep 60")]);
  expect(running[0].state).toBe("running");

  const stopped = collapseToolPairs([
    ev("stop", "Stop", "Done", { status: "idle" }),
    ev("pre", "PreToolUse", "Bash: sleep 60"),
  ]);
  expect(stopped.map((s) => s.state)).toEqual(["done", "done"]);
});

test("a failure whose call is the only open one of its tool is one failed step with both ids", () => {
  const steps = collapseToolPairs([
    ev("fail", "PostToolUseFailure", "Bash: Exit code 1", { status: "error", received_at: "2026-11-21T12:00:05Z" }),
    ev("pre", "PreToolUse", "Bash: false", { received_at: "2026-11-21T12:00:01Z" }),
    START,
  ]);
  expect(steps).toHaveLength(2);
  expect(steps[0]).toMatchObject({
    event_id: "fail",
    eventIds: ["fail", "pre"],
    state: "failed",
    callMessage: "Bash: false",
    received_at: "2026-11-21T12:00:05Z",
  });
});

test("a paired failure is described as the command and the error, never as done", () => {
  const [step] = collapseToolPairs([
    ev("fail", "PostToolUseFailure", "Bash: line one\nline two", { status: "error" }),
    ev("pre", "PreToolUse", "Bash: make test"),
    START,
  ]);
  const { description, error } = describeStep(step, { cwd: CWD });
  expect(description).toMatchObject({ kind: "command", tool: "Bash", summary: "make test" });
  expect(error).toEqual({ detailLines: ["line one", "line two"], truncated: false });
  expect(step.state).toBe("failed");
});

test("the error text of a paired failure is bounded like any message: the cut mark is taken off", () => {
  const [step] = collapseToolPairs([
    ev("fail", "PostToolUseFailure", `Bash: boom ${CUT_MARK}`, { status: "error" }),
    ev("pre", "PreToolUse", "Bash: make"),
    START,
  ]);
  expect(describeStep(step).error).toEqual({ detailLines: ["boom"], truncated: true });
});

test("a paired failure that reported no text has an error with no lines", () => {
  const [step] = collapseToolPairs([
    ev("fail", "PostToolUseFailure", "Bash: {}", { status: "error" }),
    ev("pre", "PreToolUse", "Bash: make"),
    START,
  ]);
  expect(describeStep(step).error).toEqual({ detailLines: [], truncated: false });
});

test("a step that is not a paired failure has no error to describe", () => {
  const steps = collapseToolPairs([
    ev("lone", "PostToolUseFailure", "Read: {}", { status: "error" }),
    ev("post", "PostToolUse", "Bash: ls"),
    ev("pre", "PreToolUse", "Bash: ls"),
  ]);
  expect(steps).toHaveLength(2);
  expect(steps.map((s) => describeStep(s).error)).toEqual([null, null]);
});

test("a notification or a permission prompt inside the call does not keep its failure apart", () => {
  const steps = collapseToolPairs([
    ev("fail", "PostToolUseFailure", "Bash: denied", { status: "error" }),
    ev("note", "Notification", "Claude needs your permission to use Bash", { status: "waiting" }),
    ev("perm", "PermissionRequest", "Bash: rm -rf build", { status: "waiting" }),
    ev("pre", "PreToolUse", "Bash: rm -rf build"),
    START,
  ]);
  expect(steps.map((s) => [s.event_id, s.eventIds, s.state])).toEqual([
    ["fail", ["fail", "pre"], "failed"],
    ["note", ["note"], "waiting"],
    ["perm", ["perm"], "waiting"],
    ["start", ["start"], "done"],
  ]);
});

test("two parallel calls of one tool where one failed stay two rows: the failure is not attached to a guess", () => {
  // Pre A, Pre B, then a failure that names only "Bash": it is A's or B's, nothing says which.
  const steps = collapseToolPairs([
    ev("fail", "PostToolUseFailure", "Bash: oops", { status: "error" }),
    ev("preB", "PreToolUse", "Bash: ls b"),
    ev("preA", "PreToolUse", "Bash: ls a"),
  ]);
  expect(steps.map((s) => [s.event_id, s.eventIds, s.callMessage])).toEqual([
    ["fail", ["fail"], null],
    ["preB", ["preB"], null],
    ["preA", ["preA"], null],
  ]);
  expect(steps[0].state).toBe("failed");
});

test("two parallel calls, one Post and one failure: the call without a Post is the failed one", () => {
  // Pre A, Pre B, Post A, failure: A succeeded, so the failure can only be B's.
  const steps = collapseToolPairs([
    ev("fail", "PostToolUseFailure", "Bash: oops", { status: "error" }),
    ev("postA", "PostToolUse", "Bash: ls a"),
    ev("preB", "PreToolUse", "Bash: ls b"),
    ev("preA", "PreToolUse", "Bash: ls a"),
    START,
  ]);
  expect(steps.map((s) => [s.event_id, s.eventIds, s.state, s.callMessage])).toEqual([
    ["fail", ["fail", "preB"], "failed", "Bash: ls b"],
    ["postA", ["postA", "preA"], "done", null],
    ["start", ["start"], "done", null],
  ]);
});

test("a failure of one tool is not matched to an open call of another", () => {
  const steps = collapseToolPairs([
    ev("fail", "PostToolUseFailure", "Read: {}", { status: "error" }),
    ev("pre", "PreToolUse", "Bash: sleep 5"),
  ]);
  expect(steps.map((s) => [s.event_id, s.eventIds])).toEqual([
    ["fail", ["fail"]],
    ["pre", ["pre"]],
  ]);
});

test("a failure with no call in the window stays one failed step", () => {
  const steps = collapseToolPairs([
    ev("fail", "PostToolUseFailure", "Bash: Exit code 2", { status: "error" }),
    ev("prompt", "UserPromptSubmit", "build it"),
  ]);
  expect(steps.map((s) => [s.event_id, s.eventIds, s.state, s.callMessage])).toEqual([
    ["fail", ["fail"], "failed", null],
    ["prompt", ["prompt"], "done", null],
  ]);
});

test("a failure never reaches over a prompt or a stop to a call before it", () => {
  const steps = collapseToolPairs([
    ev("fail", "PostToolUseFailure", "Bash: boom", { status: "error" }),
    ev("prompt", "UserPromptSubmit", "again"),
    ev("pre", "PreToolUse", "Bash: make"),
  ]);
  expect(steps.map((s) => s.eventIds)).toEqual([["fail"], ["prompt"], ["pre"]]);
});

test("a failure listed after its call (older than it) is not paired with it", () => {
  // Newest first, so the Pre is listed first: it is the later event.
  const steps = collapseToolPairs([
    ev("pre", "PreToolUse", "Bash: make"),
    ev("fail", "PostToolUseFailure", "Bash: boom", { status: "error" }),
  ]);
  expect(steps.map((s) => [s.event_id, s.eventIds])).toEqual([
    ["pre", ["pre"]],
    ["fail", ["fail"]],
  ]);
});

test("a retry after a failure: each failure and Post goes with its own call", () => {
  // Oldest first: Pre1, fail1, Pre2, fail2, Pre3, Post3.
  const steps = collapseToolPairs([
    ev("post3", "PostToolUse", "Bash: make"),
    ev("pre3", "PreToolUse", "Bash: make"),
    ev("fail2", "PostToolUseFailure", "Bash: no", { status: "error" }),
    ev("pre2", "PreToolUse", "Bash: make"),
    ev("fail1", "PostToolUseFailure", "Bash: no", { status: "error" }),
    ev("pre1", "PreToolUse", "Bash: make"),
    START,
  ]);
  expect(steps.map((s) => [s.eventIds, s.state])).toEqual([
    [["post3", "pre3"], "done"],
    [["fail2", "pre2"], "failed"],
    [["fail1", "pre1"], "failed"],
    [["start"], "done"],
  ]);
});

test("two failures in a row with two calls open stay as they are: either could be either", () => {
  const steps = collapseToolPairs([
    ev("fail2", "PostToolUseFailure", "Bash: no", { status: "error" }),
    ev("fail1", "PostToolUseFailure", "Bash: no", { status: "error" }),
    ev("pre2", "PreToolUse", "Bash: make b"),
    ev("pre1", "PreToolUse", "Bash: make a"),
  ]);
  expect(steps.map((s) => s.eventIds)).toEqual([["fail2"], ["fail1"], ["pre2"], ["pre1"]]);
});

test("a call that never got a Post or a failure is still running beside a paired failure", () => {
  const steps = collapseToolPairs([
    ev("fail", "PostToolUseFailure", "Read: no such file", { status: "error" }),
    ev("preRead", "PreToolUse", "Read: /a"),
    ev("preBash", "PreToolUse", "Bash: sleep 60"),
    START,
  ]);
  expect(steps.map((s) => [s.event_id, s.eventIds, s.state])).toEqual([
    ["fail", ["fail", "preRead"], "failed"],
    ["preBash", ["preBash"], "running"],
    ["start", ["start"], "done"],
  ]);
});

test("a failure with no tool name is never paired", () => {
  const steps = collapseToolPairs([
    ev("fail", "PostToolUseFailure", ": {}", { status: "error" }),
    ev("pre", "PreToolUse", "Bash: make"),
  ]);
  expect(steps.map((s) => s.eventIds)).toEqual([["fail"], ["pre"]]);
});

test("a list that starts in the middle of a run pairs no failure: its call may be the one that was cut off", () => {
  // Pre A (older than the list), Pre B, failure of A, B still running: the lone Pre in the list is B's.
  const cutOff = [
    ev("fail", "PostToolUseFailure", "Bash: boom", { status: "error" }),
    ev("preB", "PreToolUse", "Bash: sleep 60"),
  ];
  expect(collapseToolPairs(cutOff).map((s) => s.eventIds)).toEqual([["fail"], ["preB"]]);
  // The same events after a prompt are a whole run: B is the only call that can have failed.
  expect(collapseToolPairs([...cutOff, START]).map((s) => s.eventIds)).toEqual([["fail", "preB"], ["start"]]);
});

test("a tool whose name starts another's is a different tool; an MCP tool is matched by its whole name", () => {
  const steps = collapseToolPairs([
    ev("failMcp", "PostToolUseFailure", "mcp__srv__tool: nope", { status: "error" }),
    ev("failOut", "PostToolUseFailure", "BashOutput: nope", { status: "error" }),
    ev("preOut", "PreToolUse", "BashOutput: abc"),
    ev("preMcp2", "PreToolUse", "mcp__srv__tool2: x"),
    ev("preMcp", "PreToolUse", "mcp__srv__tool: x"),
    ev("preBash", "PreToolUse", "Bash: ls"),
    START,
  ]);
  expect(steps.map((s) => s.eventIds)).toEqual([
    ["failMcp", "preMcp"],
    ["failOut", "preOut"],
    ["preMcp2"],
    ["preBash"],
    ["start"],
  ]);
});

test("a call with no argument (the bare tool name) is paired with its failure", () => {
  const steps = collapseToolPairs([
    ev("fail", "PostToolUseFailure", "Skill: unknown skill", { status: "error" }),
    ev("pre", "PreToolUse", "Skill"),
    START,
  ]);
  expect(steps.map((s) => s.eventIds)).toEqual([["fail", "pre"], ["start"]]);
});

test("every other event is its own step and the order stays newest first", () => {
  const steps = collapseToolPairs([
    ev("n", "Notification", "Claude needs your permission", { status: "waiting" }),
    ev("post", "PostToolUse", "Read: /a/b.ts"),
    ev("pre", "PreToolUse", "Read: /a/b.ts"),
    ev("prompt", "UserPromptSubmit", "Fix it"),
    ev("start", "SessionStart", ""),
  ]);
  expect(steps.map((s) => [s.event_id, s.state])).toEqual([
    ["n", "waiting"],
    ["post", "done"],
    ["prompt", "done"],
    ["start", "done"],
  ]);
});

test("parallel tool calls pair with their own Pre, and a call still open is running", () => {
  // Newest first: Post B, Post A, Pre B, Pre A, then Pre C that has not finished.
  const steps = collapseToolPairs([
    ev("c", "PreToolUse", "Bash: sleep 5"),
    ev("postB", "PostToolUse", "Bash: ls b"),
    ev("postA", "PostToolUse", "Bash: ls a"),
    ev("preB", "PreToolUse", "Bash: ls b"),
    ev("preA", "PreToolUse", "Bash: ls a"),
  ]);
  expect(steps.map((s) => [s.event_id, s.eventIds, s.state])).toEqual([
    ["c", ["c"], "running"],
    ["postB", ["postB", "preB"], "done"],
    ["postA", ["postA", "preA"], "done"],
  ]);
});

test("the same command run twice is two steps, and a Post never reaches over a prompt", () => {
  const twice = collapseToolPairs([
    ev("post2", "PostToolUse", "Bash: make"),
    ev("pre2", "PreToolUse", "Bash: make"),
    ev("post1", "PostToolUse", "Bash: make"),
    ev("pre1", "PreToolUse", "Bash: make"),
  ]);
  expect(twice.map((s) => s.eventIds)).toEqual([
    ["post2", "pre2"],
    ["post1", "pre1"],
  ]);

  const apart = collapseToolPairs([
    ev("post", "PostToolUse", "Bash: make"),
    ev("prompt", "UserPromptSubmit", "again"),
    ev("pre", "PreToolUse", "Bash: make"),
  ]);
  expect(apart.map((s) => s.event_id)).toEqual(["post", "prompt", "pre"]);
});

test("no events, no steps", () => {
  expect(collapseToolPairs([])).toEqual([]);
});

test("a path that climbs out with .. is never shortened, so the real target stays visible", () => {
  const climbing = "/home/user/a/b/c/d/../../../../../etc/shadow";
  expect(cleanCommand(`rm -rf ${climbing}`, CWD).command).toBe(`rm -rf ${climbing}`);
  expect(shortenPath(climbing, 5)).toBe(climbing);
  const deepFile = "/home/user/project/../../../srv/a/b/c/d/e/f/g/h/passwd";
  expect(describe_("PreToolUse", `Read: ${deepFile}`).summary).toContain("../../../srv/a/b/c/d/e/f/g/h/");
});

test("a permission prompt inside a call does not split its Pre from its Post", () => {
  // Newest first: Post, the Notification and PermissionRequest between, then Pre.
  const steps = collapseToolPairs([
    ev("post", "PostToolUse", "Bash: rm -rf build"),
    ev("note", "Notification", "Claude needs your permission to use Bash", { status: "waiting" }),
    ev("perm", "PermissionRequest", "Bash: rm -rf build", { status: "waiting" }),
    ev("pre", "PreToolUse", "Bash: rm -rf build"),
  ]);
  expect(steps.map((s) => [s.event_id, s.eventIds])).toEqual([
    ["post", ["post", "pre"]],
    ["note", ["note"]],
    ["perm", ["perm"]],
  ]);
});

test("a call waiting on its permission prompt is running, one that was denied is over", () => {
  const pending = collapseToolPairs([
    ev("perm", "PermissionRequest", "Bash: make", { status: "waiting" }),
    ev("pre", "PreToolUse", "Bash: make"),
  ]);
  expect(pending.map((s) => [s.event_id, s.state])).toEqual([
    ["perm", "waiting"],
    ["pre", "running"],
  ]);

  const denied = collapseToolPairs([
    ev("stop", "Stop", "Understood", { status: "idle" }),
    ev("perm", "PermissionRequest", "Bash: make", { status: "waiting" }),
    ev("pre", "PreToolUse", "Bash: make"),
  ]);
  expect(denied.find((s) => s.event_id === "pre")?.state).toBe("done");
});
