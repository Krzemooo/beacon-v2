import type { SessionEvent, SessionStatus } from "./api/client";

/*
 * Turning what a session reported into something readable.
 *
 * Everything here is pure (no React, no I/O) and every input is untrusted
 * text from a session: the functions return plain data (strings, token
 * lists), never markup, so a component renders it as React text nodes.
 *
 * What the reporter sends (see `build_message` in reporter/beacon_reporter.py):
 * one `message` per event. A tool call is "<Tool>: <argument>", a Stop is the
 * assistant's answer as flattened markdown, a prompt is the user's text. A
 * message that was too long for its hook's limit is cut and ends in CUT_MARK
 * (the reporter does it, the server does the same for what it still has to
 * cut), so the panel needs no knowledge of any limit.
 */

/** The single character that ends a message the reporter or the server cut. */
export const CUT_MARK = "\u2026";

/** Between the lines of a multi-line text squeezed into one line. */
const LINE_BREAK = " \u21b5 ";

/** The first segments and the last segments a shortened path keeps. */
const KEEP_HEAD = 2;
const KEEP_TAIL = 2;
/** A path in a command longer than this is shortened in the middle. */
const COMMAND_PATH_MAX = 40;
/** A file's directory longer than this is shortened (it has a line of its own). */
const FILE_DIR_MAX = 56;

// --- a tool call --------------------------------------------------------------

export type EventKind =
  | "prompt"
  | "command"
  | "file"
  | "search"
  | "web"
  | "agent"
  | "mcp"
  | "skill"
  | "tool"
  | "finished"
  | "notice"
  | "failed"
  | "start"
  | "end"
  | "other";

/** The part of an event the description needs (a `SessionEvent` has more). */
export type EventInput = Pick<SessionEvent, "hook_event_name" | "status" | "message">;

// The tools the reporter names. A closed list for a message with no hook
// name (the monitor only has the text), so a prompt that happens to start
// "Note: ..." is not taken for a tool. When the hook says "this is a tool
// call" any single word before the colon is accepted.
const KNOWN_TOOLS: readonly string[] = [
  "Bash",
  "BashOutput",
  "KillShell",
  "Read",
  "Edit",
  "MultiEdit",
  "Write",
  "NotebookEdit",
  "LS",
  "Grep",
  "Glob",
  "WebSearch",
  "WebFetch",
  "Task",
  "Agent",
  "TodoWrite",
  "ToolSearch",
  "Skill",
];

const TOOL_HOOKS: readonly string[] = ["PreToolUse", "PostToolUse", "PostToolUseFailure"];
// Hooks whose message is a tool call, though they are not tool results.
const TOOL_MESSAGE_HOOKS: readonly string[] = [...TOOL_HOOKS, "PermissionRequest"];

/** "Bash: ls" -> { name: "Bash", argument: "ls" }; null when it is not a tool message. */
export function parseToolMessage(
  message: string,
  { trusted = false }: { trusted?: boolean } = {},
): { name: string; argument: string } | null {
  const match = /^([A-Za-z][A-Za-z0-9_-]*)(?::\s*([\s\S]*))?$/.exec(message.trim());
  if (!match) return null;
  const name = match[1];
  if (!trusted && !KNOWN_TOOLS.includes(name) && !name.startsWith("mcp__")) return null;
  return { name, argument: (match[2] ?? "").trim() };
}

function toolKind(name: string): EventKind {
  if (name.startsWith("mcp__")) return "mcp";
  switch (name) {
    case "Bash":
    case "BashOutput":
    case "KillShell":
      return "command";
    case "Read":
    case "Edit":
    case "MultiEdit":
    case "Write":
    case "NotebookEdit":
    case "LS":
      return "file";
    case "Grep":
    case "Glob":
      return "search";
    case "WebFetch":
    case "WebSearch":
      return "web";
    case "Task":
    case "Agent":
      return "agent";
    case "Skill":
      return "skill";
    default:
      return "tool";
  }
}

/** True for the kinds that are a tool call (they get a tool chip and a verb). */
export function isToolKind(kind: EventKind): boolean {
  return ["command", "file", "search", "web", "agent", "mcp", "skill", "tool"].includes(kind);
}

// The hooks that make a "turn": what was asked and what was answered. They mirror the
// server's `last_turn_*` (a SubagentStop is not one: it is a subagent's answer, not the session's).
const TURN_HOOKS: readonly string[] = ["UserPromptSubmit", "Stop"];

/** True for the hook of a prompt or a final answer, the events the timeline shows by default. */
export function isTurnHook(hook: string | null): boolean {
  return hook !== null && TURN_HOOKS.includes(hook);
}

// --- the description ------------------------------------------------------------

export type EventDescription = {
  kind: EventKind;
  /** The text of the label chip: the tool name, "MCP", or "Finished", "Notice"... */
  label: string;
  /** The tool's name ("Bash"; for an MCP tool its own name, "beacon_whoami"); null when not a tool call. */
  tool: string | null;
  /** The MCP server ("beacon"); null for any other event. */
  server: string | null;
  /** One cleaned line: what to show where there is room for one. */
  summary: string;
  /** The cleaned text split into lines, for a "show more". Empty when there is no text. */
  detailLines: string[];
  /** The message without the tool name and the markdown left as written (trimmed). */
  text: string;
  /** For a file tool: `dir` keeps its trailing slash ("src/", "/etc/nginx/"), empty for a bare name. */
  path: { dir: string; name: string } | null;
  /** For a command that began with `cd <dir inside the session's cwd>`: that dir, relative to the cwd. */
  where: string | null;
  /** The message ends in the cut mark; `text`, `summary` and `detailLines` do not carry it. */
  truncated: boolean;
  /** Show the summary in monospace (commands, paths, patterns). */
  mono: boolean;
};

type Context = { cwd?: string | null };

/** The hooks whose message is prose, not a tool call. */
const PROSE_HOOKS: Record<string, { kind: EventKind; label: string }> = {
  UserPromptSubmit: { kind: "prompt", label: "Prompt" },
  Stop: { kind: "finished", label: "Finished" },
  SubagentStop: { kind: "finished", label: "Subagent finished" },
  Notification: { kind: "notice", label: "Notice" },
  SessionStart: { kind: "start", label: "Started" },
  SessionEnd: { kind: "end", label: "Ended" },
};

// Without a hook name the monitor can only guess from the status, the same way
// `describeMessage` (sessions.ts) does.
const PROSE_BY_STATUS: Record<SessionStatus, { kind: EventKind; label: string }> = {
  working: { kind: "other", label: "Message" },
  idle: { kind: "finished", label: "Finished" },
  waiting: { kind: "notice", label: "Notice" },
  error: { kind: "failed", label: "Failed" },
  done: { kind: "end", label: "Ended" },
};

/**
 * Describe one event for display: what kind it is, one clean line, the lines
 * behind it. `cwd` is the session's directory: a path inside it is shown
 * relative, and a `cd` into it is dropped from a command.
 */
export function describeEvent(event: EventInput, { cwd = null }: Context = {}): EventDescription {
  const raw = (event.message ?? "").trim();
  // The mark is shown by the components (muted, with a tooltip), so it is
  // taken off the text here and never appears twice.
  const truncated = raw.endsWith(CUT_MARK);
  const text = truncated ? raw.slice(0, -CUT_MARK.length).trimEnd() : raw;
  const hook = event.hook_event_name;
  const base: EventDescription = {
    kind: "other",
    label: "Event",
    tool: null,
    server: null,
    summary: "",
    detailLines: [],
    text,
    path: null,
    where: null,
    truncated,
    mono: false,
  };

  const prose = hook ? PROSE_HOOKS[hook] : undefined;
  if (prose) return describeProse(base, prose.kind, prose.label);

  const tool = parseToolMessage(text, { trusted: hook !== null && TOOL_MESSAGE_HOOKS.includes(hook) });
  if (tool) {
    const failed = hook === "PostToolUseFailure" || event.status === "error";
    return describeTool({ ...base, text: tool.argument }, tool, failed, normalizeCwd(cwd));
  }

  if (hook === "PostToolUseFailure") return describeProse(base, "failed", "Failed");
  if (hook) return describeProse(base, "other", hook);
  const guess = PROSE_BY_STATUS[event.status];
  return describeProse(base, guess.kind, guess.label);
}

function describeProse(base: EventDescription, kind: EventKind, label: string): EventDescription {
  const lines = plainLines(parseMarkdown(base.text));
  const fallback = kind === "start" ? "Session started" : kind === "end" ? "Session ended" : "";
  return {
    ...base,
    kind,
    label,
    summary: lines.length > 0 ? lines.join(LINE_BREAK) : fallback,
    detailLines: lines,
  };
}

function describeTool(
  base: EventDescription,
  call: { name: string; argument: string },
  failed: boolean,
  cwd: string | null,
): EventDescription {
  const kind = toolKind(call.name);
  const argument = call.argument;

  // A failed tool reports no text, only "{}" (the reporter has nothing better).
  if (failed && (argument === "" || argument === "{}")) {
    return { ...base, kind: "failed", label: call.name, tool: call.name, summary: "no details reported" };
  }

  const described = describeArgument(base, kind, call.name, argument, cwd);
  return failed ? { ...described, kind: "failed" } : described;
}

function describeArgument(
  base: EventDescription,
  kind: EventKind,
  name: string,
  argument: string,
  cwd: string | null,
): EventDescription {
  const lines = argument === "" ? [] : argument.replace(/\r\n?/g, "\n").split("\n");
  const squeezed = (list: string[]) =>
    list
      .map((line) => line.trim())
      .filter((line) => line !== "")
      .join(LINE_BREAK);

  switch (kind) {
    case "command": {
      const { command, where } = cleanCommand(argument, cwd);
      const commandLines = trimBlankEnds(command.split("\n"));
      return {
        ...base,
        kind,
        label: name,
        tool: name,
        where,
        summary: squeezed(commandLines),
        detailLines: commandLines,
        mono: true,
      };
    }
    case "file": {
      const path = splitPath(argument, cwd);
      return {
        ...base,
        kind,
        label: name,
        tool: name,
        path,
        summary: path ? path.dir + path.name : "",
        detailLines: path ? [path.dir + path.name] : [],
        mono: true,
      };
    }
    case "mcp": {
      const rest = name.slice("mcp__".length);
      const split = rest.indexOf("__");
      const server = split === -1 ? rest : rest.slice(0, split);
      const mcpTool = split === -1 ? "" : rest.slice(split + 2);
      const head = mcpTool ? `${server} \u00b7 ${mcpTool}` : server;
      const tail = squeezed(lines);
      return {
        ...base,
        kind,
        label: "MCP",
        tool: mcpTool || server,
        server,
        summary: tail ? `${head} ${tail}` : head,
        detailLines: lines,
        mono: true,
      };
    }
    default:
      return {
        ...base,
        kind,
        label: name,
        tool: name,
        summary: squeezed(lines),
        detailLines: trimBlankEnds(lines),
        // A pattern or a URL is code-like; a task description or a skill is prose.
        mono: kind === "search" || kind === "web" || kind === "tool",
      };
  }
}

function trimBlankEnds(lines: string[]): string[] {
  let start = 0;
  let end = lines.length;
  while (start < end && lines[start].trim() === "") start += 1;
  while (end > start && lines[end - 1].trim() === "") end -= 1;
  return lines.slice(start, end).map((line) => line.trimEnd());
}

// --- Bash cleanup ----------------------------------------------------------------

// `set -e`, `set -euo pipefail`, `set -o pipefail`: a shell option line that
// scripts begin with. It ends at a newline, `;`, `&&` or the end of the text.
const SET_PREFIX = /^set[ \t]+[-+][A-Za-z]+(?:[ \t]+[-+]?[A-Za-z]+)*[ \t]*(?:\r?\n|;|&&|$)/;
// `cd <dir>` and what ends it: `&&`, `;` or a newline.
const CD_PREFIX = /^cd[ \t]+("[^"]*"|'[^']*'|[^\s;&|]+)[ \t]*(?:&&|;|\r?\n)/;

function normalizeCwd(cwd: string | null | undefined): string | null {
  if (!cwd) return null;
  const trimmed = cwd.replace(/\/+$/, "");
  return trimmed === "" ? null : trimmed;
}

/** `dir` relative to `root` ("" for the root itself), or null when it is outside. */
function relativeTo(dir: string, root: string): string | null {
  const clean = dir.replace(/\/+$/, "");
  if (clean === root) return "";
  return clean.startsWith(`${root}/`) ? clean.slice(root.length + 1) : null;
}

function escapeRegExp(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/**
 * Take the noise off the front of a shell command and shorten its paths.
 * Only leading `set -e...` lines and a leading `cd <dir>` into the session's
 * directory are removed; the rest is never reordered or rewritten, apart
 * from the cwd prefix of a path (`./`) and the middle of a very long path.
 * If nothing would be left, the original command is returned.
 */
export function cleanCommand(
  command: string,
  cwd: string | null | undefined,
): { command: string; where: string | null } {
  const root = normalizeCwd(cwd);
  const original = command.replace(/\r\n?/g, "\n").trim();
  let rest = original;
  let where: string | null = null;

  for (;;) {
    const set = SET_PREFIX.exec(rest);
    if (set) {
      rest = rest.slice(set[0].length).trimStart();
      continue;
    }
    const cd = CD_PREFIX.exec(rest);
    if (cd && root) {
      const quoted = cd[1][0] === '"' || cd[1][0] === "'";
      const relative = relativeTo(quoted ? cd[1].slice(1, -1) : cd[1], root);
      if (relative !== null) {
        if (relative !== "") where = relative;
        rest = rest.slice(cd[0].length).trimStart();
        continue;
      }
    }
    break;
  }

  if (rest === "") return { command: shortenPaths(original, root), where: null };
  return { command: shortenPaths(rest, root), where };
}

/** `<cwd>/x` -> `./x`, then the middle of any very long absolute path -> `…`. */
function shortenPaths(text: string, root: string | null): string {
  // A path starts where the previous character cannot be part of one.
  const start = "(?<![\\w.~/:-])";
  let result = text;
  if (root) result = result.replace(new RegExp(`${start}${escapeRegExp(root)}/`, "g"), "./");
  return result.replace(new RegExp(`${start}/[^\\s'"\`;&|()<>=,]+`, "g"), (path) =>
    shortenPath(path, COMMAND_PATH_MAX),
  );
}

/**
 * `/a/b/c/d/e/file` -> `/a/b/…/e/file`: keep the first and last segments of
 * a path longer than `max`. A path with too few segments is left whole, and so
 * is one with a `..` in it: the hidden middle could be what leaves the
 * directory (`/home/u/x/y/z/../../../etc/passwd`), so it must stay visible.
 */
export function shortenPath(path: string, max: number): string {
  if (path.length <= max) return path;
  const segments = path.split("/").filter((s) => s !== "");
  if (segments.length <= KEEP_HEAD + KEEP_TAIL || segments.includes("..")) return path;
  const head = segments.slice(0, KEEP_HEAD).join("/");
  const tail = segments.slice(-KEEP_TAIL).join("/");
  const shortened = `${path.startsWith("/") ? "/" : ""}${head}/\u2026/${tail}${path.endsWith("/") ? "/" : ""}`;
  return shortened.length < path.length ? shortened : path;
}

// --- file paths --------------------------------------------------------------------

/** The directory (kept with its slash) and the file name of a path, relative to the cwd when inside it. */
function splitPath(argument: string, cwd: string | null): { dir: string; name: string } | null {
  let path = (argument.split("\n")[0] ?? "").trim();
  if (path === "") return null;
  if (cwd && path.startsWith(`${cwd}/`)) path = path.slice(cwd.length + 1);
  const trimmed = path.length > 1 ? path.replace(/\/+$/, "") : path;
  const slash = trimmed.lastIndexOf("/");
  return {
    dir: shortenPath(trimmed.slice(0, slash + 1), FILE_DIR_MAX),
    name: trimmed.slice(slash + 1),
  };
}

// --- markdown, safely -----------------------------------------------------------------

export type Inline =
  | { kind: "text"; text: string }
  | { kind: "code"; text: string }
  | { kind: "bold"; children: Inline[] };

export type Block =
  | { kind: "paragraph"; inlines: Inline[] }
  // Only with `parseMarkdown(text, { headings: true })`; otherwise a heading is a bold paragraph.
  | { kind: "heading"; level: number; inlines: Inline[] }
  | { kind: "list"; ordered: boolean; items: Inline[][] }
  | { kind: "table"; header: Inline[][]; rows: Inline[][][] }
  | { kind: "pre"; text: string };

// **bold** (not around spaces, so "2 ** 3" stays), `code`, [text](url).
const INLINE = /\*\*(?=\S)(.+?)(?<=\S)\*\*|`([^`\n]+)`|\[([^\]\n]+)\]\(([^)\s]*)\)/g;

function pushText(into: Inline[], text: string): void {
  if (text === "") return;
  const last = into[into.length - 1];
  if (last && last.kind === "text") last.text += text;
  else into.push({ kind: "text", text });
}

/**
 * Inline markdown of one line: bold, code and links. A link keeps its text
 * only (the target is never used, so a `javascript:` link has no effect).
 * Anything else, `<b>` included, stays literal text.
 */
export function parseInline(line: string, allowBold = true): Inline[] {
  const result: Inline[] = [];
  let from = 0;
  for (const match of line.matchAll(INLINE)) {
    const [whole, bold, code, linkText] = match;
    const index = match.index;
    if (bold !== undefined && !allowBold) continue;
    pushText(result, line.slice(from, index));
    if (bold !== undefined) result.push({ kind: "bold", children: parseInline(bold, false) });
    else if (code !== undefined) result.push({ kind: "code", text: code });
    else pushText(result, linkText);
    from = index + whole.length;
  }
  pushText(result, line.slice(from));
  return result;
}

const FENCE = /^```/;
const HEADING = /^(#{1,6})\s+(.*)$/;
const LIST_ITEM = /^([-*+]|\d+[.)])\s+(.*)$/;
const RULE = /^(?:-{3,}|\*{3,}|_{3,})$/;

function splitRow(line: string): string[] {
  const inner = line.replace(/^\|/, "").replace(/\|$/, "");
  return inner.split("|").map((cell) => cell.trim());
}

function isSeparatorRow(cells: string[]): boolean {
  return cells.length > 0 && cells.every((cell) => /^:?-+:?$/.test(cell));
}

function rowInlines(cells: string[]): Inline[] {
  const result: Inline[] = [];
  cells.forEach((cell, i) => {
    if (i > 0) pushText(result, " \u00b7 ");
    for (const inline of parseInline(cell)) {
      if (inline.kind === "text") pushText(result, inline.text);
      else result.push(inline);
    }
  });
  return result;
}

/**
 * A small markdown reader for what an assistant's answer looks like once the
 * reporter flattened it: paragraphs, `**bold**`, `` `code` ``, headings
 * (shown as bold), `- ` lists, fenced code and pipe tables. Anything it does
 * not recognise stays plain text. A table is a table only when its second
 * row is the `|---|---|` separator (a message cut by the server often is
 * not); otherwise each row becomes a line `cell · cell`.
 *
 * A heading is a bold paragraph, which suits a message squeezed into a list
 * row. A page that shows the text as a document asks for `headings: true` and
 * gets heading blocks that keep their level.
 */
export function parseMarkdown(source: string, { headings = false } = {}): Block[] {
  const lines = source.replace(/\r\n?/g, "\n").split("\n");
  const blocks: Block[] = [];
  let paragraph: string[] = [];

  const flushParagraph = () => {
    if (paragraph.length === 0) return;
    const inlines: Inline[] = [];
    paragraph.forEach((line, i) => {
      if (i > 0) pushText(inlines, "\n");
      for (const inline of parseInline(line)) {
        if (inline.kind === "text") pushText(inlines, inline.text);
        else inlines.push(inline);
      }
    });
    blocks.push({ kind: "paragraph", inlines });
    paragraph = [];
  };

  let i = 0;
  while (i < lines.length) {
    const line = lines[i].trim();

    if (line === "" || RULE.test(line)) {
      flushParagraph();
      i += 1;
    } else if (FENCE.test(line)) {
      flushParagraph();
      const code: string[] = [];
      i += 1;
      // An unclosed fence runs to the end: the server's cut often lands inside one.
      while (i < lines.length && !FENCE.test(lines[i].trim())) {
        code.push(lines[i].trimEnd());
        i += 1;
      }
      i += 1;
      blocks.push({ kind: "pre", text: code.join("\n") });
    } else if (HEADING.test(line)) {
      flushParagraph();
      const [, hashes, content] = HEADING.exec(line)!;
      if (headings) {
        // Models write "### **Title**" all the time: the bold is real inside a heading.
        blocks.push({ kind: "heading", level: hashes.length, inlines: parseInline(content) });
      } else {
        // A heading shown as a bold paragraph: bold inside it is already bold, so its
        // markers are dropped instead of being shown as asterisks.
        const flat = parseInline(content).flatMap((inline) =>
          inline.kind === "bold" ? inline.children : [inline],
        );
        blocks.push({ kind: "paragraph", inlines: [{ kind: "bold", children: flat }] });
      }
      i += 1;
    } else if (line.startsWith("|")) {
      flushParagraph();
      const rows: string[][] = [];
      while (i < lines.length && lines[i].trim().startsWith("|")) {
        rows.push(splitRow(lines[i].trim()));
        i += 1;
      }
      blocks.push(tableBlock(rows));
    } else if (LIST_ITEM.test(line)) {
      flushParagraph();
      const ordered = /^\d/.test(line);
      const items: Inline[][] = [];
      while (i < lines.length && LIST_ITEM.test(lines[i].trim())) {
        items.push(parseInline(LIST_ITEM.exec(lines[i].trim())![2]));
        i += 1;
      }
      blocks.push({ kind: "list", ordered, items });
    } else {
      paragraph.push(line);
      i += 1;
    }
  }
  flushParagraph();
  return blocks;
}

function tableBlock(rows: string[][]): Block {
  const isTable = rows.length >= 2 && !isSeparatorRow(rows[0]) && isSeparatorRow(rows[1]);
  if (isTable) {
    return {
      kind: "table",
      header: rows[0].map((cell) => parseInline(cell)),
      rows: rows
        .slice(2)
        .filter((row) => !isSeparatorRow(row))
        .map((row) => row.map((cell) => parseInline(cell))),
    };
  }
  const lines = rows.filter((row) => !isSeparatorRow(row)).map(rowInlines);
  const inlines: Inline[] = [];
  lines.forEach((line, index) => {
    if (index > 0) pushText(inlines, "\n");
    for (const inline of line) {
      if (inline.kind === "text") pushText(inlines, inline.text);
      else inlines.push(inline);
    }
  });
  return { kind: "paragraph", inlines };
}

function inlineText(inlines: Inline[]): string {
  return inlines.map((i) => (i.kind === "bold" ? inlineText(i.children) : i.text)).join("");
}

/** The blocks as plain lines: no `**`, backticks or pipes; a table row is `cell · cell`. */
export function plainLines(blocks: Block[]): string[] {
  const lines: string[] = [];
  for (const block of blocks) {
    switch (block.kind) {
      case "heading":
        lines.push(inlineText(block.inlines));
        break;
      case "paragraph":
        // Soft line breaks inside a paragraph read as spaces.
        lines.push(inlineText(block.inlines).replace(/\s*\n\s*/g, " "));
        break;
      case "list":
        for (const item of block.items) lines.push(inlineText(item));
        break;
      case "table":
        for (const row of [block.header, ...block.rows]) {
          lines.push(row.map(inlineText).join(" \u00b7 "));
        }
        break;
      case "pre":
        lines.push(...block.text.split("\n").filter((l) => l.trim() !== ""));
        break;
    }
  }
  return lines.filter((line) => line !== "");
}

// --- steps: one row per tool call ------------------------------------------------------

export type StepState = "running" | "done" | "failed" | "waiting";

type StepEvent = Pick<SessionEvent, "event_id" | "hook_event_name" | "status" | "message">;

/** An event as one step of the session; a tool call's Pre and its Post (or its failure) are one step. */
export type EventStep<E extends StepEvent = SessionEvent> = E & {
  /** Every event merged into the step, newest first (the step's own `event_id` is the first). */
  eventIds: string[];
  state: StepState;
  /**
   * Set when a failure was paired with its call: the call's own message (the
   * PreToolUse's, "Bash: make"), while the step's `message` is the failure's.
   * Null for every other step.
   */
  callMessage: string | null;
};

// A permission prompt happens inside a tool call: Pre, PermissionRequest (and
// the Notification that tells the user), then Post once it is allowed. They
// belong to the call, so they do not end the run of tool events.
const INSIDE_A_CALL: readonly string[] = ["PermissionRequest", "Notification"];

/** True for the events a run of tool calls is made of; a prompt or a stop ends the run. */
function continuesRun(hook: string | null): boolean {
  return hook !== null && (TOOL_HOOKS.includes(hook) || INSIDE_A_CALL.includes(hook));
}

/** The tool a call's message names ("Bash: ls" -> "Bash"); null when it names none. */
function toolOf(event: StepEvent): string | null {
  return parseToolMessage(event.message ?? "", { trusted: true })?.name ?? null;
}

/** The Pre of the Post at `index`: the nearest older unclaimed PreToolUse with the same message. */
function findPre(events: StepEvent[], index: number, claimed: Set<number>): number {
  const post = events[index];
  for (let j = index + 1; j < events.length; j += 1) {
    const hook = events[j].hook_event_name;
    // Parallel tool calls interleave (Pre A, Pre B, Post A, Post B), but a
    // prompt or a stop ends the run of tool events.
    if (!continuesRun(hook)) return -1;
    if (hook === "PreToolUse" && !claimed.has(j) && events[j].message === post.message) return j;
  }
  return -1;
}

/**
 * The Pre of each PostToolUseFailure that can be named without guessing, as
 * failure index -> Pre index. A failure carries only the tool's name and the
 * error, never the command, so it belongs to a Pre only when that Pre is the
 * one call of that tool still open when the failure came. Read oldest first:
 * a Pre opens a call, the Post that matched it (`claimed`) closes it for good
 * (a call that succeeded did not fail), a pairable failure closes the one open
 * call, and a prompt or a stop ends the run (what was open is over). With two
 * or more open calls of the tool the failure could be any of them, so it is
 * left alone and so are they; they stay open, because one of them is still
 * unaccounted for. With none open its call is not in the window. The same
 * goes for a list that starts in the middle of a run (the API sends only the
 * newest events): a call from before it may be the one that failed, so no
 * failure is paired until a prompt or a stop has begun a run the list holds whole.
 */
function pairFailures(events: StepEvent[], claimed: Set<number>): Map<number, number> {
  const pairs = new Map<number, number>();
  let open: number[] = [];
  let startsMidRun = events.length > 0 && continuesRun(events[events.length - 1].hook_event_name);
  for (let index = events.length - 1; index >= 0; index -= 1) {
    const hook = events[index].hook_event_name;
    if (hook === "PreToolUse") {
      if (!claimed.has(index)) open.push(index);
    } else if (hook === "PostToolUseFailure") {
      const tool = toolOf(events[index]);
      const candidates = tool === null || startsMidRun ? [] : open.filter((pre) => toolOf(events[pre]) === tool);
      if (candidates.length === 1) {
        pairs.set(index, candidates[0]);
        open = open.filter((pre) => pre !== candidates[0]);
      }
    } else if (!continuesRun(hook)) {
      open = [];
      startsMidRun = false;
    }
  }
  return pairs;
}

function stateOf(events: StepEvent[], index: number, pairedFailures: Set<number>): StepState {
  const event = events[index];
  if (event.hook_event_name === "PostToolUseFailure" || event.status === "error") return "failed";
  if (event.hook_event_name === "PreToolUse") {
    // A Pre with no Post is still running when everything newer is a Pre or a
    // Post (parallel calls), the permission prompt it is waiting on, or the
    // failure of another call that was matched to its own Pre. Once a prompt,
    // a stop or a failure that could not be matched followed, it is over:
    // denied, interrupted, failed, or its Post was never sent.
    const newer = events.slice(0, index);
    const running = newer.every(
      (e, i) =>
        e.hook_event_name === "PreToolUse" ||
        e.hook_event_name === "PostToolUse" ||
        INSIDE_A_CALL.includes(e.hook_event_name ?? "") ||
        pairedFailures.has(i),
    );
    return running ? "running" : "done";
  }
  return event.status === "waiting" ? "waiting" : "done";
}

/**
 * Merge each PreToolUse with its PostToolUse (the same message) into one
 * step, so a tool call is listed once. `events` come newest first and so
 * do the steps; a merged step keeps the Post's timestamp and both ids.
 * A PostToolUseFailure is merged the same way into a failed step, but only
 * when its call is certain (`pairFailures`); otherwise it stays its own
 * failed step and its Pre stays a step of its own.
 */
export function collapseToolPairs<E extends StepEvent>(eventsNewestFirst: E[]): EventStep<E>[] {
  const events = eventsNewestFirst;
  const claimed = new Set<number>();
  const postPre = new Map<number, number>();
  events.forEach((event, index) => {
    if (event.hook_event_name !== "PostToolUse") return;
    const pre = findPre(events, index, claimed);
    if (pre !== -1) {
      claimed.add(pre);
      postPre.set(index, pre);
    }
  });
  const failurePre = pairFailures(events, claimed);
  const merged = new Set([...claimed, ...failurePre.values()]);
  const pairedFailures = new Set(failurePre.keys());

  const steps: EventStep<E>[] = [];
  events.forEach((event, index) => {
    if (merged.has(index)) return;
    const post = postPre.get(index);
    if (post !== undefined) {
      steps.push({ ...event, eventIds: [event.event_id, events[post].event_id], state: "done", callMessage: null });
      return;
    }
    const failedCall = failurePre.get(index);
    if (failedCall !== undefined) {
      steps.push({
        ...event,
        eventIds: [event.event_id, events[failedCall].event_id],
        state: "failed",
        callMessage: events[failedCall].message,
      });
      return;
    }
    steps.push({
      ...event,
      eventIds: [event.event_id],
      state: stateOf(events, index, pairedFailures),
      callMessage: null,
    });
  });
  return steps;
}

/** What a failed call reported: the lines of the error text (none when it gave none). */
export type StepError = { detailLines: string[]; truncated: boolean };

/**
 * Describe a step for display. A failure paired with its call is described
 * as the call (`description`, from the Pre's message) and the error text
 * (`error`, from the failure's): the command and what went wrong. Any other
 * step is just `describeEvent` and has no `error`.
 */
export function describeStep<E extends StepEvent>(
  step: EventStep<E>,
  context: Context = {},
): { description: EventDescription; error: StepError | null } {
  if (step.callMessage === null) return { description: describeEvent(step, context), error: null };
  const description = describeEvent(
    { hook_event_name: "PreToolUse", status: "working", message: step.callMessage },
    context,
  );
  const raw = (step.message ?? "").trim();
  const truncated = raw.endsWith(CUT_MARK);
  const text = truncated ? raw.slice(0, -CUT_MARK.length).trimEnd() : raw;
  // The reporter has nothing to say for a tool that returned no text: it sends "{}".
  const argument = parseToolMessage(text, { trusted: true })?.argument ?? "";
  const lines = argument === "" || argument === "{}" ? [] : argument.replace(/\r\n?/g, "\n").split("\n");
  return { description, error: { detailLines: trimBlankEnds(lines), truncated } };
}
