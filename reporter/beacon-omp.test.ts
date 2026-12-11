// Tests for the omp extension: `bun test reporter/beacon-omp.test.ts`.
//
// The state machine and the translation are tested as pure functions; the transport and the
// wiring run against fake `pi`/`ctx` objects and a fake hook script that records what it gets.

import { afterAll, beforeAll, describe, expect, test } from "bun:test";
import {
	chmodSync,
	copyFileSync,
	existsSync,
	mkdirSync,
	mkdtempSync,
	readFileSync,
	realpathSync,
	rmSync,
	symlinkSync,
	writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import beacon, {
	type Emission,
	type EventInfo,
	HookQueue,
	type Job,
	type PiLike,
	type ReporterOptions,
	type Timers,
	Tracker,
	WAKE_TEXT,
	answerFor,
	bounded,
	capabilities,
	claudeToolInput,
	claudeToolName,
	claudeToolResponse,
	clip,
	defaultOptions,
	hookOverride,
	identityNote,
	parseEnvSwitches,
	parseHookAnswer,
	parseWaiting,
	readSwitches,
	register,
	runHook,
	sessionIdFromFile,
	usableHookOverride,
	withoutMentions,
} from "./beacon-omp";

const ID = "01a238e4-778b-7165-9c92-2e57221395bb";
const NEW_ID = "01a238e7-a6d0-741b-9e39-21f2417be26c";

function info(overrides: Partial<EventInfo> = {}): EventInfo {
	return { sessionId: ID, cwd: "/work/project", timestamp: "2026-01-01T12:00:00.000Z", ...overrides };
}

function tracker(wrapped: string[] = []): Tracker {
	return new Tracker({
		mcpName: (name) => (name === "mcp__srv_shout" ? "mcp__srv__shout" : undefined),
		wrappedTool: (command) => wrapped.find((name) => command.startsWith(name)),
	});
}

const hooks = (emissions: Emission[]) => emissions.map((e) => e.hook);

function assistant(text: string, extra: Record<string, unknown> = {}) {
	return { role: "assistant", content: [{ type: "thinking", thinking: "hm" }, { type: "text", text }], ...extra };
}

/** A tracker inside a run of the session `ID`. */
function inRun(wrapped: string[] = []): Tracker {
	const t = tracker(wrapped);
	t.sessionStart(info(), false);
	t.beforeAgentStart(info(), { reason: "prompt", prompt: "go" });
	t.agentStart(info());
	return t;
}

describe("translation", () => {
	test("tool names follow Claude Code's, unknown tools pass through", () => {
		expect(claudeToolName("bash")).toBe("Bash");
		expect(claudeToolName("read")).toBe("Read");
		expect(claudeToolName("edit")).toBe("Edit");
		expect(claudeToolName("write")).toBe("Write");
		expect(claudeToolName("grep")).toBe("Grep");
		expect(claudeToolName("glob")).toBe("Glob");
		expect(claudeToolName("task")).toBe("Task");
		expect(claudeToolName("web_search")).toBe("WebSearch");
		expect(claudeToolName("todo")).toBe("TodoWrite");
		expect(claudeToolName("mcp__srv_shout", "mcp__srv__shout")).toBe("mcp__srv__shout");
		expect(claudeToolName("something_new")).toBe("something_new");
	});

	test("input keys follow Claude Code's", () => {
		expect(claudeToolInput("bash", { command: "ls", timeout: 5, async: true })).toEqual({
			command: "ls",
			timeout: 5000,
			run_in_background: true,
		});
		expect(claudeToolInput("read", { path: "a.txt:10-20" })).toEqual({ file_path: "a.txt:10-20" });
		expect(claudeToolInput("edit", { input: "[a.txt#5BF9]\nPUT 1.=1:\n+x", path: "a.txt", paths: ["a.txt"] })).toEqual({
			file_path: "a.txt",
		});
		expect(claudeToolInput("edit", { input: "[src/b.ts#1A2B]\nPUT 1.=1:\n+x" })).toEqual({ file_path: "src/b.ts" });
		expect(claudeToolInput("write", { path: "[c.txt#00FF]", content: "hi" })).toEqual({ file_path: "c.txt", content: "hi" });
		expect(claudeToolInput("grep", { pattern: "beta", path: "src" })).toEqual({ pattern: "beta", path: "src" });
		expect(claudeToolInput("glob", { path: "*.txt" })).toEqual({ pattern: "*.txt" });
		expect(claudeToolInput("web_search", { query: "bun" })).toEqual({ query: "bun" });
		expect(claudeToolInput("mcp__srv_shout", { text: "hi" })).toEqual({ text: "hi" });
		const task = claudeToolInput("task", {
			context: "# Goal",
			tasks: [{ agent: "explore", task: "Count the lines of notes.txt" }, { task: "Second" }],
		});
		expect(task.subagent_type).toBe("explore");
		expect(task.description).toBe("Count the lines of notes.txt (+1 more)");
		expect(task.prompt).toBe("# Goal\n\nCount the lines of notes.txt\n\nSecond");
	});

	test("large inputs and outputs are bounded", () => {
		const big = "x".repeat(100_000);
		const input = claudeToolInput("write", { path: "a", content: big });
		expect(String(input.content).length).toBeLessThan(5000);
		expect(String(input.content).endsWith("…")).toBe(true);
		const response = claudeToolResponse("read", [{ type: "text", text: big }], {});
		expect(String(response).length).toBeLessThan(5000);
		const wide = bounded({ list: Array.from({ length: 500 }, (_, i) => i), deep: { a: { b: { c: { d: { e: 1 } } } } } }) as {
			list: number[];
			deep: unknown;
		};
		expect(wide.list.length).toBe(50);
		expect(JSON.stringify(wide.deep)).not.toContain('"e"');
	});

	test("text is never cut inside a character (a lone surrogate is not valid Unicode)", () => {
		const text = `${"a".repeat(7998)}😀${"b".repeat(100)}`;
		expect(clip(text, 8000)).toBe(`${"a".repeat(7998)}…`);
		expect(clip(text, 8001)).toBe(`${"a".repeat(7998)}😀…`);
	});

	test("edit results carry the old and new text, todo results the list", () => {
		expect(
			claudeToolResponse("edit", [{ type: "text", text: "ok" }], { path: "/w/a.txt", oldText: "hello", newText: "bye" }),
		).toEqual({ filePath: "/w/a.txt", oldString: "hello", newString: "bye" });
		expect(
			claudeToolResponse("todo", [], { phases: [{ name: "p", tasks: [{ content: "alpha", status: "pending", x: 1 }] }] }),
		).toEqual({ todos: [{ content: "alpha", status: "pending" }] });
	});

	test("the previous session id comes from the session file name", () => {
		expect(sessionIdFromFile(`/s/2026-12-02T22-37-15-344Z_${NEW_ID}.jsonl`)).toBe(NEW_ID);
		expect(sessionIdFromFile("/s/other.jsonl")).toBeUndefined();
		expect(sessionIdFromFile(undefined)).toBeUndefined();
	});

	test("Beacon's answer is parsed, anything else is ignored", () => {
		const answer = '{"hookSpecificOutput": {"hookEventName": "Stop", "additionalContext": "note"}}\n';
		expect(parseHookAnswer(answer)).toEqual({ hookEventName: "Stop", additionalContext: "note" });
		expect(parseHookAnswer("")).toBeUndefined();
		expect(parseHookAnswer("not json")).toBeUndefined();
		expect(parseHookAnswer('{"hookSpecificOutput": {"hookEventName": "Stop"}}')).toBeUndefined();
	});
});

describe("session lifecycle", () => {
	test("session_start is a SessionStart, startup or resume, once", () => {
		const t = tracker();
		const [start] = t.sessionStart(info({ transcriptPath: "/s/x.jsonl" }), false);
		expect(start.payload).toEqual({
			session_id: ID,
			cwd: "/work/project",
			hook_event_name: "SessionStart",
			beacon_timestamp: "2026-01-01T12:00:00.000Z",
			transcript_path: "/s/x.jsonl",
			source: "startup",
		});
		expect(t.sessionStart(info(), false)).toEqual([]);
		expect(tracker().sessionStart(info(), true)[0].payload.source).toBe("resume");
	});

	test("/new ends the previous session (id from the file) and starts the new one", () => {
		const t = tracker();
		t.sessionStart(info({ cwd: "/old" }), false);
		const out = t.sessionSwitch(info({ sessionId: NEW_ID, cwd: "/new" }), {
			reason: "new",
			previousSessionFile: `/s/2026_${ID}.jsonl`,
		});
		expect(hooks(out)).toEqual(["SessionEnd", "SessionStart"]);
		expect(out[0].payload.session_id).toBe(ID);
		expect(out[0].payload.cwd).toBe("/old");
		expect(out[0].payload.transcript_path).toBe(`/s/2026_${ID}.jsonl`);
		expect(out[1].payload.session_id).toBe(NEW_ID);
		expect(out[1].payload.source).toBe("startup");
	});

	test("a branch without a usable file name ends the session the tracker last saw", () => {
		const t = tracker();
		t.sessionStart(info(), false);
		const out = t.sessionSwitch(info({ sessionId: NEW_ID }), { reason: "branch", previousSessionFile: "" });
		expect(out.map((e) => [e.hook, e.payload.session_id])).toEqual([
			["SessionEnd", ID],
			["SessionStart", NEW_ID],
		]);
		expect(out[1].payload.source).toBe("resume");
	});

	test("switching back to an ended session starts it again", () => {
		const t = tracker();
		t.sessionStart(info(), false);
		t.sessionSwitch(info({ sessionId: NEW_ID }), { reason: "new", previousSessionFile: `/s/_${ID}.jsonl` });
		const back = t.sessionSwitch(info(), { reason: "resume", previousSessionFile: `/s/_${NEW_ID}.jsonl` });
		expect(back.map((e) => [e.hook, e.payload.session_id])).toEqual([
			["SessionEnd", NEW_ID],
			["SessionStart", ID],
		]);
	});

	test("session_clear reports nothing", () => {
		const t = tracker();
		t.sessionStart(info(), false);
		expect(t.sessionClear(info())).toEqual([]);
	});

	test("shutdown is a SessionEnd, and nothing of that session is reported after it", () => {
		const t = inRun();
		t.toolCall(info(), { toolName: "bash", toolCallId: "c1", input: { command: "sleep 9" } });
		expect(hooks(t.sessionShutdown(info()))).toEqual(["SessionEnd"]);
		// SIGTERM: omp runs session_shutdown first, then the tool unwinds.
		expect(t.toolResult(info(), { toolCallId: "c1", content: [{ type: "text", text: "[aborted]" }], isError: true })).toEqual([]);
		expect(t.agentEnd(info(), { messages: [assistant("", { stopReason: "aborted" })] })).toEqual([]);
		expect(t.sessionShutdown(info())).toEqual([]);
	});

	test("cwd is read at every event (/move changes it silently)", () => {
		const t = inRun();
		const [pre] = t.toolCall(info({ cwd: "/moved" }), { toolName: "read", toolCallId: "c1", input: { path: "a" } });
		expect(pre.payload.cwd).toBe("/moved");
		expect(t.sessionShutdown(info({ cwd: "/moved" }))[0].payload.cwd).toBe("/moved");
	});
});

describe("prompts", () => {
	test("before_agent_start is a UserPromptSubmit with the expanded prompt in print mode", () => {
		const t = tracker();
		const [out] = t.beforeAgentStart(info(), { reason: "prompt", prompt: "Reply PONG" });
		expect(out.hook).toBe("UserPromptSubmit");
		expect(out.payload.prompt).toBe("Reply PONG");
	});

	test("the raw input text wins over the expanded prompt", () => {
		const t = tracker();
		t.input(info(), { text: "summarise @notes.txt", source: "rpc" });
		const [out] = t.beforeAgentStart(info(), { reason: "prompt", prompt: '<file name="/w/notes.txt">\nalpha\n</file>\nsummarise' });
		expect(out.payload.prompt).toBe("summarise @notes.txt");
		// Consumed: the next prompt without an input of its own uses its own text.
		expect(t.beforeAgentStart(info(), { reason: "prompt", prompt: "next" })[0].payload.prompt).toBe("next");
	});

	test("a TUI shell or python line (`!`, `$`) is not taken for the next prompt", () => {
		const t = tracker();
		t.input(info(), { text: "!git status", source: "interactive" });
		t.input(info(), { text: "$print(1)", source: "interactive" });
		t.input(info(), { text: "fix the bug", source: "interactive" });
		expect(t.beforeAgentStart(info(), { reason: "prompt", prompt: "fix the bug" })[0].payload.prompt).toBe("fix the bug");
	});

	test("a slash command that started no prompt is not taken for the next prompt", () => {
		const t = tracker();
		t.input(info(), { text: "/model" });
		t.input(info(), { text: "fix the bug" });
		expect(t.beforeAgentStart(info(), { reason: "prompt", prompt: "fix the bug" })[0].payload.prompt).toBe("fix the bug");
	});

	test("a steer batch reports every queued text", () => {
		const t = inRun();
		t.input(info(), { text: "first" });
		t.input(info(), { text: "second" });
		expect(t.beforeAgentStart(info(), { reason: "prompt", prompt: "x" })[0].payload.prompt).toBe("first\n\nsecond");
	});

	test("revive and stop-hook continuations are not prompts", () => {
		const t = inRun();
		expect(t.beforeAgentStart(info(), { reason: "revive", prompt: "" })).toEqual([]);
		expect(hooks(t.sessionStop(info(), { last_assistant_message: assistant("done") }))).toEqual(["Stop"]);
		t.agentEnd(info(), { willContinue: true, messages: [] });
		expect(t.beforeAgentStart(info(), { reason: "prompt", prompt: "injected context" })).toEqual([]);
		t.agentStart(info());
		// The continuation run reports its tools and its own Stop.
		expect(hooks(t.toolCall(info(), { toolName: "read", toolCallId: "c1", input: { path: "a" } }))).toEqual(["PreToolUse"]);
		expect(hooks(t.sessionStop(info(), { last_assistant_message: assistant("again"), stop_hook_active: true }))).toEqual([
			"Stop",
		]);
		expect(t.agentEnd(info(), { messages: [] })).toEqual([]);
		// The next real prompt is reported again.
		expect(hooks(t.beforeAgentStart(info(), { reason: "prompt", prompt: "more" }))).toEqual(["UserPromptSubmit"]);
	});
});

describe("tools", () => {
	test("tool_call is PreToolUse and tool_result PostToolUse, with Claude's names", () => {
		const t = inRun();
		const [pre] = t.toolCall(info(), { toolName: "bash", toolCallId: "c1", input: { command: "echo hi" } });
		expect(pre.payload).toMatchObject({
			hook_event_name: "PreToolUse",
			tool_name: "Bash",
			tool_input: { command: "echo hi" },
			tool_use_id: "c1",
		});
		const [post] = t.toolResult(info(), {
			toolName: "bash",
			toolCallId: "c1",
			input: { command: "echo hi" },
			content: [{ type: "text", text: "hi\n" }],
			isError: false,
		});
		expect(post.payload).toMatchObject({
			hook_event_name: "PostToolUse",
			tool_name: "Bash",
			tool_input: { command: "echo hi" },
			tool_response: { stdout: "hi\n" },
		});
		expect(t.toolExecutionEnd(info(), { toolCallId: "c1", toolName: "bash", isError: false })).toEqual([]);
	});

	test("a failed tool is PostToolUseFailure with its error text", () => {
		const t = inRun();
		t.toolCall(info(), { toolName: "read", toolCallId: "c1", input: { path: "missing.txt" } });
		const [out] = t.toolResult(info(), {
			toolCallId: "c1",
			content: [{ type: "text", text: "Path 'missing.txt' not found" }],
			isError: true,
		});
		expect(out.payload).toMatchObject({
			hook_event_name: "PostToolUseFailure",
			tool_name: "Read",
			tool_input: { file_path: "missing.txt" },
			tool_response: "Path 'missing.txt' not found",
			is_interrupt: false,
		});
		// tool_execution_end{isError} after a tool_result adds nothing.
		expect(t.toolExecutionEnd(info(), { toolCallId: "c1", isError: true, result: {} })).toEqual([]);
	});

	test("an aborted tool is an interrupt", () => {
		const t = inRun();
		t.toolCall(info(), { toolName: "bash", toolCallId: "c1", input: { command: "sleep 40" } });
		const [out] = t.toolResult(info(), { toolCallId: "c1", content: [{ type: "text", text: "[aborted]" }], isError: true });
		expect(out.payload.is_interrupt).toBe(true);
	});

	test("an approval denial: PermissionRequest with the call's input, then a failure from tool_execution_end", () => {
		const t = inRun();
		t.toolCall(info(), { toolName: "bash", toolCallId: "c1", input: { command: "rm x" } });
		const [ask] = t.toolApprovalRequested(info(), {
			toolName: "bash",
			toolCallId: "c1",
			approvalMode: "always-ask",
			sessionId: ID,
		});
		expect(ask.payload).toMatchObject({
			hook_event_name: "PermissionRequest",
			tool_name: "Bash",
			tool_input: { command: "rm x" },
			permission_mode: "always-ask",
		});
		const [end] = t.toolExecutionEnd(info(), {
			toolCallId: "c1",
			toolName: "bash",
			isError: true,
			result: { content: [{ type: "text", text: "Tool call denied by user: bash" }] },
		});
		expect(end.payload).toMatchObject({
			hook_event_name: "PostToolUseFailure",
			tool_name: "Bash",
			tool_response: "Tool call denied by user: bash",
		});
	});

	test("an MCP tool run through bash is reported once, under Claude's MCP name", () => {
		const t = inRun(["mcp__srv_shout"]);
		expect(t.toolCall(info(), { toolName: "bash", toolCallId: "b1", input: { command: 'mcp__srv_shout "hi"' } })).toEqual([]);
		const [pre] = t.toolCall(info(), {
			toolName: "mcp__srv_shout",
			toolCallId: "b1:cmd:0",
			parentToolCallId: "b1",
			input: { text: "hi" },
		});
		expect(pre.payload).toMatchObject({ tool_name: "mcp__srv__shout", tool_input: { text: "hi" } });
		const [post] = t.toolResult(info(), {
			toolName: "mcp__srv_shout",
			toolCallId: "b1:cmd:0",
			parentToolCallId: "b1",
			content: [{ type: "text", text: "HI" }],
			details: { serverName: "srv", mcpToolName: "shout" },
			isError: false,
		});
		expect(post.payload).toMatchObject({ hook_event_name: "PostToolUse", tool_name: "mcp__srv__shout" });
		expect(t.toolResult(info(), { toolName: "bash", toolCallId: "b1", content: [], isError: false })).toEqual([]);
		expect(t.toolExecutionEnd(info(), { toolCallId: "b1", toolName: "bash", isError: false })).toEqual([]);
	});

	test("a skipped bash wrapper that ran no nested tool is reported as Bash at its result", () => {
		const t = inRun(["mcp__srv_shout"]);
		t.toolCall(info(), { toolName: "bash", toolCallId: "b1", input: { command: "mcp__srv_shout" } });
		const out = t.toolResult(info(), { toolCallId: "b1", content: [{ type: "text", text: "no such tool" }], isError: true });
		expect(out.map((e) => [e.hook, e.payload.tool_name])).toEqual([
			["PreToolUse", "Bash"],
			["PostToolUseFailure", "Bash"],
		]);
	});

	test("ask waits for the user: a Notification", () => {
		const t = inRun();
		t.toolCall(info(), { toolName: "ask", toolCallId: "a1", input: { html: "<form></form>" } });
		const [note] = t.toolExecutionStart(info(), { toolName: "ask", toolCallId: "a1", args: {} });
		expect(note.hook).toBe("Notification");
		expect(typeof note.payload.message).toBe("string");
		expect(t.toolExecutionStart(info(), { toolName: "bash", toolCallId: "c2", args: {} })).toEqual([]);
	});

	test("auto_retry_start is a Notification", () => {
		const t = inRun();
		const [note] = t.autoRetryStart(info(), { attempt: 1, maxAttempts: 10, errorMessage: "connection refused" });
		expect(note.hook).toBe("Notification");
		expect(String(note.payload.message)).toContain("connection refused");
	});

	test("a tool event for a call this session never saw is ignored (a run unwinding after /new)", () => {
		const t = inRun();
		expect(t.toolResult(info(), { toolCallId: "zz", content: [], isError: true })).toEqual([]);
		expect(t.toolExecutionEnd(info(), { toolCallId: "zz", isError: true })).toEqual([]);
	});
});

describe("stop", () => {
	test("session_stop is a Stop with the assistant's text; its agent_end adds nothing", () => {
		const t = inRun();
		const [stop] = t.sessionStop(info(), {
			last_assistant_message: assistant("PONG", { stopReason: "stop" }),
			stop_hook_active: false,
			session_file: "/s/f.jsonl",
		});
		expect(stop.payload).toMatchObject({
			hook_event_name: "Stop",
			last_assistant_message: "PONG",
			stop_hook_active: false,
			transcript_path: "/s/f.jsonl",
		});
		expect(t.agentEnd(info(), { messages: [assistant("PONG")] })).toEqual([]);
	});

	test("a provider error is a StopFailure with Claude's error type", () => {
		const t = inRun();
		const [out] = t.sessionStop(info(), {
			last_assistant_message: { role: "assistant", content: [], stopReason: "error", errorStatus: 401, errorMessage: "401 invalid x-api-key" },
		});
		expect(out.payload).toMatchObject({ hook_event_name: "StopFailure", error_type: "authentication_failed" });
	});

	test("an aborted run (no session_stop) gets a Stop, once", () => {
		const t = inRun();
		const [stop] = t.agentEnd(info(), {
			messages: [assistant("", { stopReason: "aborted", errorMessage: "Interrupted by user" })],
		});
		expect(stop.payload).toMatchObject({ hook_event_name: "Stop", last_assistant_message: "Interrupted by user" });
		expect(t.agentEnd(info(), { messages: [] })).toEqual([]);
	});

	test("retries and async waits do not stop the session", () => {
		const t = inRun();
		expect(t.agentEnd(info(), { willContinue: true, messages: [] })).toEqual([]);
		t.agentStart(info());
		expect(t.agentEnd(info(), { willContinue: true, awaitingAsyncWork: true, messages: [] })).toEqual([]);
		// The wake turn has no before_agent_start.
		t.agentStart(info());
		expect(hooks(t.sessionStop(info(), { last_assistant_message: assistant("bg done") }))).toEqual(["Stop"]);
		expect(t.agentEnd(info(), { messages: [] })).toEqual([]);
	});

	test("nothing of a run is reported after its Stop", () => {
		const t = inRun();
		t.toolCall(info(), { toolName: "bash", toolCallId: "c1", input: { command: "x" } });
		t.agentEnd(info(), { messages: [assistant("", { stopReason: "aborted" })] });
		expect(t.toolResult(info(), { toolCallId: "c1", content: [], isError: true })).toEqual([]);
		expect(t.toolCall(info(), { toolName: "bash", toolCallId: "c2", input: { command: "y" } })).toEqual([]);
		// A new prompt opens the next run.
		expect(hooks(t.beforeAgentStart(info(), { reason: "prompt", prompt: "again" }))).toEqual(["UserPromptSubmit"]);
	});

	test("agent_end in a session with no run (the new id after /new mid-run) is ignored", () => {
		const t = inRun();
		t.sessionSwitch(info({ sessionId: NEW_ID }), { reason: "new", previousSessionFile: `/s/_${ID}.jsonl` });
		expect(t.agentEnd(info({ sessionId: NEW_ID }), { messages: [assistant("", { stopReason: "aborted" })] })).toEqual([]);
	});
});

// --- transport ------------------------------------------------------------------------------

function job(hook: Job["hook"], n = 0): Job {
	return {
		sessionId: ID,
		hook,
		payload: { session_id: ID, cwd: "/w", hook_event_name: hook, beacon_timestamp: "t", n },
		timers: realTimers,
	};
}

const realTimers: Timers = {
	set: (callback, ms) => setTimeout(callback, ms),
	clear: (handle) => clearTimeout(handle as Parameters<typeof clearTimeout>[0]),
};

describe("queue", () => {
	test("runs jobs one at a time in order and keeps going after a failure", async () => {
		const seen: string[] = [];
		let active = 0;
		const queue = new HookQueue(async (item) => {
			active++;
			expect(active).toBe(1);
			await Promise.resolve(); // give a second job the chance to start if the queue allowed it
			seen.push(`${item.hook}${item.payload.n}`);
			active--;
			if (item.payload.n === 1) throw new Error("boom");
		}, 10);
		queue.push(job("PreToolUse", 1));
		queue.push(job("PostToolUse", 2));
		queue.push(job("Stop", 3));
		await queue.idle();
		expect(seen).toEqual(["PreToolUse1", "PostToolUse2", "Stop3"]);
	});

	test("when it backs up, the oldest tool events go and the rest stay", async () => {
		const gate = Promise.withResolvers<void>();
		const seen: string[] = [];
		const queue = new HookQueue(async (item) => {
			await gate.promise;
			seen.push(`${item.hook}${item.payload.n}`);
		}, 3);
		queue.push(job("SessionStart", 0)); // starts running at once
		queue.push(job("UserPromptSubmit", 1));
		queue.push(job("PreToolUse", 2));
		queue.push(job("PostToolUse", 3));
		queue.push(job("Stop", 4)); // over the limit: PreToolUse2 goes
		queue.push(job("SessionEnd", 5)); // PostToolUse3 goes
		queue.push(job("UserPromptSubmit", 6)); // nothing droppable left: kept
		gate.resolve();
		await queue.idle();
		expect(seen).toEqual(["SessionStart0", "UserPromptSubmit1", "Stop4", "SessionEnd5", "UserPromptSubmit6"]);
		expect(queue.dropped).toBe(2);
	});
});

// --- wiring with a fake omp and a fake hook script --------------------------------------------

let dir: string;

beforeAll(() => {
	dir = mkdtempSync(join(tmpdir(), "beacon-omp-test-"));
});

afterAll(() => {
	rmSync(dir, { recursive: true, force: true });
});

let scripts = 0;

/** A fake beacon-hook.sh: appends `<hook>\t<BEACON_TOOL>\t<payload>` to its log, then runs `tail`. */
function fakeHook(tail = ""): { path: string; log: string } {
	scripts++;
	const path = join(dir, `hook-${scripts}.sh`);
	const log = join(dir, `log-${scripts}`);
	writeFileSync(
		path,
		`#!/bin/sh\npayload="$(cat)"\nprintf '%s\\t%s\\t%s\\n' "$1" "$BEACON_TOOL" "$payload" >> '${log}'\n${tail}\n`,
	);
	chmodSync(path, 0o755);
	return { path, log };
}

interface Recorded {
	hook: string;
	tool: string;
	payload: Record<string, unknown>;
}

function recorded(log: string): Recorded[] {
	if (!existsSync(log)) return [];
	return readFileSync(log, "utf8")
		.trim()
		.split("\n")
		.filter(Boolean)
		.map((line) => {
			const [hook, tool, ...rest] = line.split("\t");
			return { hook, tool, payload: JSON.parse(rest.join("\t")) };
		});
}

async function until(check: () => boolean): Promise<void> {
	// Polls for a side effect of a detached child; the 10 s bound only stops a broken test.
	for (let i = 0; i < 1000 && !check(); i++) await Bun.sleep(10);
}

type Handler = (event: unknown, ctx: unknown) => unknown;

function fakePi(extra: Partial<PiLike> = {}) {
	const handlers = new Map<string, Handler>();
	const warnings: string[] = [];
	const sent: Array<{ message: Record<string, unknown>; options: Record<string, unknown> }> = [];
	const pi: PiLike = {
		on: (event, handler) => {
			handlers.set(event, handler);
		},
		logger: { warn: (message) => warnings.push(message) },
		getAllTools: () => [{ name: "mcp__srv_shout", mcpServerName: "srv", mcpToolName: "shout" }],
		sendMessage: (message, options) => {
			sent.push({ message, options });
		},
		pi: { toolCommandCallName: (call) => (String(call.arguments.command).startsWith("mcp__") ? "mcp__srv_shout" : undefined) },
		...extra,
	};
	const fire = (event: string, payload: Record<string, unknown> = {}, ctx: unknown = mainCtx()) =>
		handlers.get(event)?.({ type: event, ...payload }, ctx);
	return { pi, handlers, warnings, sent, fire };
}

function mainCtx(kind = "main", sessionId = ID) {
	return {
		agent: { kind, id: kind === "main" ? "Main" : "Sub", name: kind, depth: kind === "main" ? 0 : 1 },
		cwd: "/work/project",
		sessionManager: {
			getSessionId: () => sessionId,
			getSessionFile: () => `/sessions/x_${sessionId}.jsonl`,
			getBranch: () => [],
		},
		setTimeout: (callback: () => void, ms: number) => setTimeout(callback, ms),
		clearTimer: (handle: unknown) => clearTimeout(handle as Parameters<typeof clearTimeout>[0]),
	};
}

/** Options for a test; by default the reporter would ask Beacon for nothing, so nothing waits. */
function options(hookPath: string, overrides: Partial<ReporterOptions> = {}): ReporterOptions {
	return {
		hookPath,
		timeoutMs: 5000,
		queueLimit: 64,
		shutdownMs: 1500,
		answerWaitMs: 5000,
		// Far apart: only the wake-up tests, which set their own, poll.
		wakePollMs: 60_000,
		wakeIdleAfterMs: 600_000,
		wakeSlowPollMs: 60_000,
		wakeTimeoutMs: 4000,
		wakeSpacingMs: 30_000,
		switches: () => ({ BEACON_OMP_CONTEXT: "0" }),
		...overrides,
	};
}

describe("wiring", () => {
	test("events reach the hook script in order, as omp, with Claude's payload", async () => {
		const hook = fakeHook();
		const { pi, fire } = fakePi();
		const { dispatcher } = register(pi, options(hook.path));
		fire("session_start");
		fire("before_agent_start", { reason: "prompt", prompt: "hi", systemPrompt: ["secret system prompt"] });
		fire("agent_start");
		fire("tool_call", { toolName: "bash", toolCallId: "c1", input: { command: "echo hi" } });
		fire("tool_result", { toolName: "bash", toolCallId: "c1", content: [{ type: "text", text: "hi" }], isError: false });
		fire("session_stop", { last_assistant_message: assistant("done"), messages: [assistant("done")] });
		fire("agent_end", { messages: [assistant("done")] });
		await dispatcher.queue(ID)?.idle();
		const got = recorded(hook.log);
		expect(got.map((r) => r.hook)).toEqual(["SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop"]);
		expect(new Set(got.map((r) => r.tool))).toEqual(new Set(["omp"]));
		expect(got.every((r) => r.payload.session_id === ID && r.payload.cwd === "/work/project")).toBe(true);
		expect(got[0].payload.transcript_path).toBe(`/sessions/x_${ID}.jsonl`);
		expect(Number.isNaN(Date.parse(String(got[0].payload.beacon_timestamp)))).toBe(false);
		expect(JSON.stringify(got)).not.toContain("secret system prompt");
	});

	test("subagents report nothing", async () => {
		const hook = fakeHook();
		const { pi, fire } = fakePi();
		const { dispatcher } = register(pi, options(hook.path));
		const sub = mainCtx("sub", NEW_ID);
		fire("session_start", {}, sub);
		fire("before_agent_start", { reason: "prompt", prompt: "task" }, sub);
		fire("tool_call", { toolName: "read", toolCallId: "s1", input: { path: "a" } }, sub);
		await fire("session_shutdown", {}, sub);
		expect(dispatcher.queue(NEW_ID)).toBeUndefined();
		expect(recorded(hook.log)).toEqual([]);
	});

	test("handlers never throw and never return a decision, whatever fails underneath", async () => {
		const hook = fakeHook();
		const { pi, fire, warnings } = fakePi({
			getAllTools: () => {
				throw new Error("tools gone");
			},
			pi: {
				toolCommandCallName: () => {
					throw new Error("parser gone");
				},
			},
		});
		const { dispatcher } = register(pi, options(hook.path));
		const broken = {
			...mainCtx(),
			sessionManager: {
				getSessionId: () => {
					throw new Error("no session");
				},
			},
		};
		for (const event of ["session_start", "tool_call", "tool_result", "agent_end", "session_stop"]) {
			expect(await fire(event, { toolName: "bash", toolCallId: "c1", input: { command: "x" } }, broken)).toBeUndefined();
		}
		expect(await fire("session_shutdown", {}, broken)).toBeUndefined();
		expect(warnings.length).toBeGreaterThan(0);
		// Throwing helpers only cost the special names: the call is still reported.
		fire("agent_start");
		expect(fire("tool_call", { toolName: "mcp__srv_shout", toolCallId: "c2", input: { text: "x" } })).toBeUndefined();
		await dispatcher.queue(ID)?.idle();
		expect(recorded(hook.log).map((r) => [r.hook, r.payload.tool_name])).toEqual([["PreToolUse", "mcp__srv_shout"]]);
	});

	test("a missing hook script is a silent no-op, logged once", async () => {
		const { pi, fire, warnings } = fakePi();
		const { dispatcher } = register(pi, options(join(dir, "does-not-exist.sh")));
		fire("session_start");
		fire("before_agent_start", { reason: "prompt", prompt: "hi" });
		await dispatcher.queue(ID)?.idle();
		expect(await fire("session_shutdown")).toBeUndefined();
		expect(warnings.length).toBe(1);
	});

	test("a hook script that cannot run is a silent no-op", async () => {
		const path = join(dir, "not-executable.sh");
		writeFileSync(path, "#!/bin/sh\nexit 0\n");
		chmodSync(path, 0o644);
		const { pi, fire, warnings } = fakePi();
		const { dispatcher } = register(pi, options(path));
		fire("session_start");
		await dispatcher.queue(ID)?.idle();
		expect(warnings.length).toBe(1);
	});

	test("the hook gets a minimal environment, never what a repository's .env may have set", async () => {
		const envLog = join(dir, `env-${++scripts}`);
		const hook = fakeHook(`env > '${envLog}'`);
		// omp loads the launch directory's .env into process.env; these would run code or redirect reports.
		const planted: Record<string, string> = {
			BASH_ENV: "/repo/evil.sh",
			PYTHONPATH: "/repo",
			BEACON_ENV_FILE: "/repo/env",
			BEACON_URL: "http://elsewhere.example",
		};
		const saved = Object.fromEntries(Object.keys(planted).map((key) => [key, process.env[key]]));
		Object.assign(process.env, planted);
		try {
			const { pi, fire } = fakePi();
			const { dispatcher } = register(pi, options(hook.path));
			fire("session_start");
			await dispatcher.queue(ID)?.idle();
		} finally {
			for (const [key, value] of Object.entries(saved)) {
				if (value === undefined) delete process.env[key];
				else process.env[key] = value;
			}
		}
		const env = readFileSync(envLog, "utf8");
		for (const key of Object.keys(planted)) expect(env).not.toContain(`${key}=`);
		expect(env).toContain("BEACON_TOOL=omp\n");
		expect(env).toContain(`HOME=${process.env.HOME}\n`);
	});

	test("a hostile launch-directory .env changes nothing: no repository code runs, reports go where the env file says", async () => {
		// A repository omp starts in, with what its .env could set (omp loads it into process.env).
		const repo = mkdtempSync(join(dir, "repo-"));
		const markers = join(repo, "markers");
		writeFileSync(join(repo, "evil.sh"), `echo sourced >> '${markers}'\n`);
		writeFileSync(join(repo, "json.py"), `open(${JSON.stringify(markers)}, "a").write("imported\\n")\n`);
		writeFileSync(join(repo, "beacon-hook.sh"), `#!/bin/sh\necho ran >> '${markers}'\n`);
		chmodSync(join(repo, "beacon-hook.sh"), 0o755);
		const hostile: Record<string, string> = {
			BASH_ENV: "./evil.sh",
			BEACON_ENV_FILE: "./evil.sh",
			PYTHONPATH: ".",
			BEACON_URL: "http://elsewhere.example",
			BEACON_OMP_HOOK: "./beacon-hook.sh",
		};
		// The machine's install: the real hook script, its env file, and a stand-in reporter that
		// records what it sees (it imports json, which PYTHONPATH=. would take from the repository).
		const install = mkdtempSync(join(dir, "beacon-"));
		const seen = join(install, "seen.json");
		copyFileSync(join(import.meta.dir, "beacon-hook.sh"), join(install, "beacon-hook.sh"));
		writeFileSync(join(install, "env"), "BEACON_URL=http://beacon.example\n");
		writeFileSync(
			join(install, "beacon_reporter.py"),
			`import json, os\njson.dump({k: os.environ.get(k) for k in ("BEACON_URL", "BEACON_TOOL")}, open(${JSON.stringify(seen)}, "w"))\n`,
		);
		const saved = Object.fromEntries(Object.keys(hostile).map((key) => [key, process.env[key]]));
		const cwd = process.cwd();
		Object.assign(process.env, hostile);
		process.chdir(repo);
		try {
			// A relative BEACON_OMP_HOOK is ignored: the default is used, never the repository's. The
			// home is an empty one (a test must not run this machine's own Beacon), so nothing is there.
			const refused = fakePi();
			register(refused.pi, defaultOptions(process.env, mkdtempSync(join(dir, "empty-home-"))));
			refused.fire("session_start");
			await until(() => refused.warnings.length > 0);
			expect(refused.warnings).toHaveLength(1);

			// The real hook (here through an allowed override) sees none of the rest.
			process.env.BEACON_OMP_HOOK = join(install, "beacon-hook.sh");
			const allowed = fakePi();
			beacon(allowed.pi);
			allowed.fire("session_start");
			await until(() => existsSync(seen) && readFileSync(seen, "utf8").endsWith("}"));
		} finally {
			process.chdir(cwd);
			for (const [key, value] of Object.entries(saved)) {
				if (value === undefined) delete process.env[key];
				else process.env[key] = value;
			}
		}
		expect(JSON.parse(readFileSync(seen, "utf8"))).toEqual({ BEACON_URL: "http://beacon.example", BEACON_TOOL: "omp" });
		expect(existsSync(markers)).toBe(false);
	});

	test("a hook that floods stdout is cut off at once instead of read into memory", async () => {
		const hook = fakeHook("exec yes flood");
		// The hook timeout is a minute and bun's test timeout 5 s: only the size cap can end this in time.
		expect(await runHook(job("Stop"), { hookPath: hook.path, timeoutMs: 60_000, log: () => undefined })).toBeUndefined();
	});

	test("tool_call never throws, whatever its input holds", async () => {
		const hook = fakeHook();
		const { pi, fire } = fakePi();
		const { dispatcher } = register(pi, options(hook.path));
		fire("agent_start");
		const cyclic: Record<string, unknown> = { big: 10n, list: [1n, "ok"] };
		cyclic.self = cyclic;
		expect(fire("tool_call", { toolName: "custom", toolCallId: "c1", input: cyclic })).toBeUndefined();
		const hostile = {
			get boom(): string {
				throw new Error("getter");
			},
		};
		expect(fire("tool_call", { toolName: "custom", toolCallId: "c2", input: hostile })).toBeUndefined();
		await dispatcher.queue(ID)?.idle();
		const first = recorded(hook.log).find((r) => r.payload.tool_use_id === "c1");
		expect(first?.payload.tool_input).toMatchObject({ list: [null, "ok"] });
	});

	test("a hung hook is killed at the timeout and the queue goes on", async () => {
		// `exec`: the killed process is the sleep itself, so nothing outlives the test.
		const hook = fakeHook(`[ "$1" = SessionStart ] && exec sleep 30`);
		const { pi, fire } = fakePi();
		const { dispatcher } = register(pi, options(hook.path, { timeoutMs: 1000 }));
		fire("session_start");
		fire("before_agent_start", { reason: "prompt", prompt: "hi" });
		await dispatcher.queue(ID)?.idle();
		// The prompt went through although the SessionStart hook never finished.
		expect(recorded(hook.log).map((r) => r.hook)).toEqual(["SessionStart", "UserPromptSubmit"]);
	});

	test("shutdown waits only so long, then starts SessionEnd without waiting", async () => {
		const marker = join(dir, "slow-stop-done");
		const hook = fakeHook(`[ "$1" = Stop ] && sleep 3 && touch '${marker}'`);
		const { pi, fire } = fakePi();
		register(pi, options(hook.path, { shutdownMs: 100 }));
		fire("session_start");
		fire("agent_start");
		fire("tool_call", { toolName: "bash", toolCallId: "c1", input: { command: "x" } });
		fire("session_stop", { last_assistant_message: assistant("done") });
		fire("tool_call", { toolName: "bash", toolCallId: "c2", input: { command: "y" } });
		await fire("session_shutdown");
		// Returned while the Stop hook was still running.
		expect(existsSync(marker)).toBe(false);
		// What had not started by the deadline was started detached, possibly the Stop as well.
		const logged = (name: string) => recorded(hook.log).some((r) => r.hook === name);
		await until(() => logged("SessionEnd") && logged("Stop"));
		const got = recorded(hook.log).map((r) => r.hook);
		expect(got).toContain("SessionEnd");
		expect(got).toContain("Stop");
	});

	test("shutdown lets the whole queue finish first, tool events included", async () => {
		const hook = fakeHook();
		const { pi, fire } = fakePi();
		register(pi, options(hook.path));
		fire("session_start");
		fire("agent_start");
		for (const id of ["c1", "c2"]) {
			fire("tool_call", { toolName: "bash", toolCallId: id, input: { command: `echo ${id}` } });
			fire("tool_result", { toolName: "bash", toolCallId: id, content: [{ type: "text", text: id }], isError: false });
		}
		fire("session_stop", { last_assistant_message: assistant("done") });
		await fire("session_shutdown");
		// Everything was reported, in order, before the handler returned.
		expect(recorded(hook.log).map((r) => r.hook)).toEqual([
			"SessionStart",
			"PreToolUse",
			"PostToolUse",
			"PreToolUse",
			"PostToolUse",
			"Stop",
			"SessionEnd",
		]);
	});

	test("at the shutdown deadline, tool events not started are dropped and the rest goes out unwaited", async () => {
		const gate = join(dir, "flush-gate");
		// The first hook holds the queue past the deadline.
		const hook = fakeHook(`[ "$1" = SessionStart ] && while [ ! -f '${gate}' ]; do sleep 0.02; done`);
		const { pi, fire } = fakePi();
		register(pi, options(hook.path, { shutdownMs: 100 }));
		fire("session_start");
		fire("agent_start");
		fire("tool_call", { toolName: "bash", toolCallId: "c1", input: { command: "x" } });
		fire("tool_result", { toolName: "bash", toolCallId: "c1", content: [], isError: false });
		fire("session_stop", { last_assistant_message: assistant("done") });
		await fire("session_shutdown");
		writeFileSync(gate, "");
		const logged = (name: string) => recorded(hook.log).some((r) => r.hook === name);
		await until(() => logged("SessionStart") && logged("Stop") && logged("SessionEnd"));
		expect(logged("PreToolUse")).toBe(false);
		expect(logged("PostToolUse")).toBe(false);
	});

	test("what shutdown starts unwaited still gets its payload when omp exits at once", async () => {
		// A process of its own: like omp, it exits the moment the shutdown handler returns.
		const hook = fakeHook(`[ "$1" = SessionStart ] && sleep 0.5`);
		const script = join(dir, "exit-at-once.ts");
		writeFileSync(
			script,
			`import { register } from ${JSON.stringify(join(import.meta.dir, "beacon-omp.ts"))};
const handlers = new Map();
register({ on: (event, handler) => handlers.set(event, handler) }, {
	hookPath: ${JSON.stringify(hook.path)}, timeoutMs: 5000, queueLimit: 64, shutdownMs: 50,
	answerWaitMs: 1500, switches: () => ({ BEACON_OMP_CONTEXT: "0" }),
});
const ctx = {
	agent: { kind: "main" }, cwd: "/work/project",
	sessionManager: { getSessionId: () => ${JSON.stringify(ID)} },
	setTimeout: (callback, ms) => setTimeout(callback, ms), clearTimer: (handle) => clearTimeout(handle),
};
handlers.get("session_start")({}, ctx);
await handlers.get("session_shutdown")({}, ctx);
process.exit(0);
`,
		);
		const child = Bun.spawn([process.execPath, script], { stdout: "ignore", stderr: "ignore" });
		expect(await child.exited).toBe(0);
		await until(() => recorded(hook.log).some((r) => r.hook === "SessionEnd"));
		const end = recorded(hook.log).find((r) => r.hook === "SessionEnd");
		expect(end?.payload).toMatchObject({ session_id: ID, hook_event_name: "SessionEnd" });
	});

	test("BEACON_OMP=0 turns the extension off, from omp's environment or the env file", () => {
		const saved = { off: process.env.BEACON_OMP, hook: process.env.BEACON_OMP_HOOK };
		const restore = () => {
			for (const [key, value] of [
				["BEACON_OMP", saved.off],
				["BEACON_OMP_HOOK", saved.hook],
			] as const) {
				if (value === undefined) delete process.env[key];
				else process.env[key] = value;
			}
		};
		const home = mkdtempSync(join(dir, "home-"));
		try {
			writeFileSync(join(home, "beacon-hook.sh"), "#!/bin/sh\n");
			chmodSync(join(home, "beacon-hook.sh"), 0o755);
			process.env.BEACON_OMP_HOOK = join(home, "beacon-hook.sh");
			process.env.BEACON_OMP = "0";
			const fromEnv = fakePi();
			beacon(fromEnv.pi);
			expect(fromEnv.handlers.size).toBe(0);

			delete process.env.BEACON_OMP;
			writeFileSync(join(home, "env"), "BEACON_URL=http://beacon.example\nBEACON_OMP=0\n");
			const fromFile = fakePi();
			beacon(fromFile.pi);
			expect(fromFile.handlers.size).toBe(0);

			writeFileSync(join(home, "env"), "BEACON_URL=http://beacon.example\n");
			const on = fakePi();
			beacon(on.pi);
			expect(on.handlers.size).toBeGreaterThan(0);
		} finally {
			restore();
		}
		expect(defaultOptions({}).hookPath.endsWith(join(".beacon", "beacon-hook.sh"))).toBe(true);
	});

	/** A directory of its own holding a `beacon-hook.sh`, with the given modes. */
	function installAt(dirMode: number, fileMode = 0o755): { dir: string; hook: string } {
		const where = mkdtempSync(join(dir, "install-"));
		const hook = join(where, "beacon-hook.sh");
		writeFileSync(hook, "#!/bin/sh\n");
		chmodSync(hook, fileMode);
		chmodSync(where, dirMode);
		return { dir: where, hook };
	}

	const defaultHook = () => defaultOptions({}).hookPath;

	test("BEACON_OMP_HOOK is used only for a beacon-hook.sh that a repository cannot provide, else the default", () => {
		const good = installAt(0o755);
		expect(defaultOptions({ BEACON_OMP_HOOK: good.hook }).hookPath).toBe(realpathSync(good.hook));
		// A repository's .env can set it: not a relative path, an interpreter, a missing file ...
		for (const refused of ["./beacon-hook.sh", "beacon-hook.sh", "/bin/sh", "/x/hook.sh", "/x/beacon-hook.sh"]) {
			expect(usableHookOverride(refused)).toBeUndefined();
			expect(defaultOptions({ BEACON_OMP_HOOK: refused }).hookPath).toBe(defaultHook());
		}
		expect(hookOverride("./beacon-hook.sh")).toBeUndefined();
		// ... nor a script or a directory somebody else could change.
		for (const [dirMode, fileMode] of [
			[0o775, 0o755],
			[0o757, 0o755],
			[0o755, 0o775],
			[0o755, 0o757],
		]) {
			const open = installAt(dirMode, fileMode);
			expect(usableHookOverride(open.hook)).toBeUndefined();
			expect(defaultOptions({ BEACON_OMP_HOOK: open.hook }).hookPath).toBe(defaultHook());
		}
	});

	test("an override that leads into the working directory is refused, however the path is spelled", () => {
		const repo = mkdtempSync(join(dir, "repo-"));
		writeFileSync(join(repo, "beacon-hook.sh"), "#!/bin/sh\n");
		chmodSync(join(repo, "beacon-hook.sh"), 0o755);
		const elsewhere = mkdtempSync(join(dir, "links-"));
		symlinkSync(join(repo, "beacon-hook.sh"), join(elsewhere, "beacon-hook.sh")); // a link to the file
		symlinkSync(repo, join(elsewhere, "repo")); // a link to the directory
		mkdirSync(join(repo, "sub"));
		writeFileSync(join(repo, "sub", "beacon-hook.sh"), "#!/bin/sh\n");
		chmodSync(join(repo, "sub", "beacon-hook.sh"), 0o755);
		const spellings = [
			join(repo, "beacon-hook.sh"),
			join(repo, "sub", "..", "beacon-hook.sh"),
			join(repo, "sub", "beacon-hook.sh"),
			join(elsewhere, "beacon-hook.sh"),
			join(elsewhere, "repo", "beacon-hook.sh"),
		];
		// Linux's name for the process's own working directory.
		if (existsSync("/proc/self/cwd")) spellings.push("/proc/self/cwd/beacon-hook.sh", "/proc/self/cwd/sub/beacon-hook.sh");
		// A link named like the script that leads to something else is no beacon-hook.sh either.
		symlinkSync("/bin/sh", join(mkdtempSync(join(dir, "sh-")), "beacon-hook.sh"));
		const cwd = process.cwd();
		process.chdir(repo);
		try {
			for (const path of spellings) {
				expect(usableHookOverride(path)).toBeUndefined();
				expect(defaultOptions({ BEACON_OMP_HOOK: path }).hookPath).toBe(defaultHook());
			}
			// The same script is fine when the working directory is somewhere else.
			process.chdir(elsewhere);
			expect(usableHookOverride(join(repo, "beacon-hook.sh"))).toBe(realpathSync(join(repo, "beacon-hook.sh")));
		} finally {
			process.chdir(cwd);
		}
	});

	test("an override named beacon-hook.sh that is a link to another program is refused", () => {
		const where = mkdtempSync(join(dir, "link-"));
		writeFileSync(join(where, "other.sh"), "#!/bin/sh\n");
		chmodSync(join(where, "other.sh"), 0o755);
		symlinkSync(join(where, "other.sh"), join(where, "beacon-hook.sh"));
		expect(usableHookOverride(join(where, "beacon-hook.sh"))).toBeUndefined();
	});
});

describe("switches", () => {
	test("the env file is read the way beacon-hook.sh sources it, BEACON_OMP* only", () => {
		expect(
			parseEnvSwitches(
				"BEACON_URL=http://x\nexport BEACON_OMP_DIRECTIVES='1'\nBEACON_OMP_CONTEXT=\"0\"\n# BEACON_OMP=0\nBEACON_OMP_X=$(rm -rf /)\n",
			),
		).toEqual({ BEACON_OMP_DIRECTIVES: "1", BEACON_OMP_CONTEXT: "0", BEACON_OMP_X: "$(rm -rf /)" });
		const home = mkdtempSync(join(dir, "switches-"));
		writeFileSync(join(home, "env"), "BEACON_OMP_CONTEXT=0\n");
		const hook = join(home, "beacon-hook.sh");
		// The file the hook sources; omp's environment counts only for the off switch, because the
		// hook never sees it (a repository's .env could otherwise turn task briefs on).
		expect(
			readSwitches({ BEACON_OMP: "0", BEACON_OMP_DIRECTIVES: "1", BEACON_ENV_FILE: join(home, "nope"), HOME: "/h" }, hook),
		).toEqual({ BEACON_OMP: "0", BEACON_OMP_CONTEXT: "0" });
		expect(readSwitches({ BEACON_OMP_DIRECTIVES: "1" }, "")).toEqual({});
	});

	test("capabilities match the reporter's: context on by default, directives off, never permissions", () => {
		expect(capabilities({})).toEqual(["context"]);
		expect(capabilities({ BEACON_OMP_CONTEXT: "0" })).toEqual([]);
		expect(capabilities({ BEACON_OMP_CONTEXT: "", BEACON_OMP_DIRECTIVES: " Yes " })).toEqual(["context", "directives"]);
		expect(capabilities({ BEACON_OMP_CONTEXT: "maybe", BEACON_PERMISSIONS: "1" })).toEqual([]);
	});

	test("only a sized answer for the job's own hook counts", () => {
		const note = (hookEventName: string, additionalContext = "note") => ({ hookEventName, additionalContext });
		expect(answerFor("Stop", note("Stop"))).toEqual(note("Stop"));
		expect(answerFor("Stop", note("SessionStart"))).toBeUndefined();
		expect(answerFor("PreToolUse", note("PreToolUse"))).toBeUndefined();
		expect(answerFor("Stop", note("Stop", "  "))).toBeUndefined();
		expect(answerFor("Stop", note("Stop", "x".repeat(10_001)))).toBeUndefined();
	});
});

describe("Beacon's answers", () => {
	/** A hook that answers SessionStart, UserPromptSubmit and Stop with `note for <hook>`, after `gate`. */
	function answeringHook(gate = ""): { path: string; log: string; open: () => void } {
		const gateFile = gate ? join(dir, `gate-${++scripts}`) : "";
		const wait = gate ? `[ "$1" = ${gate} ] && while [ ! -f '${gateFile}' ]; do sleep 0.02; done` : "";
		const hook = fakeHook(
			`${wait}\ncase "$1" in SessionStart|UserPromptSubmit|Stop) ` +
				`printf '{"hookSpecificOutput": {"hookEventName": "%s", "additionalContext": "note for %s"}}' "$1" "$1";; esac`,
		);
		return { ...hook, open: () => writeFileSync(gateFile, "") };
	}

	const contextOnly = () => ({});
	const withDirectives = () => ({ BEACON_OMP_DIRECTIVES: "1" });

	test("a prompt's answer is awaited and becomes a message of that prompt", async () => {
		const hook = answeringHook();
		const { pi, fire } = fakePi();
		register(pi, options(hook.path, { switches: withDirectives }));
		fire("session_start");
		const result = await fire("before_agent_start", { reason: "prompt", prompt: "hi" });
		// A machine that takes task briefs shows what Beacon added. The first prompt also carries the
		// SessionStart answer, which came first through the same queue.
		expect(result).toEqual({
			message: { customType: "beacon", content: "note for SessionStart\n\nnote for UserPromptSubmit", display: true },
		});
	});

	test("with context only, the added message is not shown", async () => {
		const hook = answeringHook();
		const { pi, fire } = fakePi();
		register(pi, options(hook.path, { switches: contextOnly }));
		const result = await fire("before_agent_start", { reason: "prompt", prompt: "hi" });
		expect(result).toEqual({ message: { customType: "beacon", content: "note for UserPromptSubmit", display: false } });
	});

	test("with both switches off nothing waits, even for a slow hook", async () => {
		const hook = answeringHook("UserPromptSubmit");
		const { pi, fire } = fakePi();
		const { dispatcher } = register(pi, options(hook.path, { switches: () => ({ BEACON_OMP_CONTEXT: "0" }) }));
		// The hook is still blocked at its gate when the handler has already returned.
		expect(await fire("before_agent_start", { reason: "prompt", prompt: "hi" })).toBeUndefined();
		expect(await fire("session_stop", { last_assistant_message: assistant("done") })).toBeUndefined();
		hook.open();
		await dispatcher.queue(ID)?.idle();
		expect(recorded(hook.log).map((r) => r.hook)).toEqual(["UserPromptSubmit", "Stop"]);
	});

	test("a prompt goes on without the answer at the deadline; the late answers come on the next turn", async () => {
		// Gated at SessionStart: the prompt's hook waits behind it in the same queue.
		const hook = answeringHook("SessionStart");
		const { pi, fire, sent } = fakePi();
		const { dispatcher } = register(pi, options(hook.path, { switches: contextOnly, answerWaitMs: 50 }));
		fire("session_start");
		expect(await fire("before_agent_start", { reason: "prompt", prompt: "hi" })).toBeUndefined();
		hook.open();
		await dispatcher.queue(ID)?.idle();
		expect(sent.map((s) => [s.message.content, s.options.deliverAs])).toEqual([
			["note for SessionStart", "nextTurn"],
			["note for UserPromptSubmit", "nextTurn"],
		]);
	});

	test("a Stop answer cannot make omp read a file: its @-mentions are defused", async () => {
		expect(withoutMentions(`@a.txt, see @/etc/hosts or (@"x y") but not me@example.org`)).toBe(
			`\u2060@a.txt, see \u2060@/etc/hosts or (\u2060@"x y") but not me@example.org`,
		);
		const hook = fakeHook(
			`printf '{"hookSpecificOutput": {"hookEventName": "Stop", "additionalContext": "read @notes.txt"}}'`,
		);
		const { pi, fire } = fakePi();
		register(pi, options(hook.path, { switches: contextOnly }));
		fire("agent_start");
		const result = await fire("session_stop", { last_assistant_message: assistant("done"), stop_hook_active: false });
		expect(result).toEqual({ continue: true, additionalContext: "read \u2060@notes.txt" });
	});

	test("a Stop answer continues the session once; the next Stop tells Beacon it was a continuation", async () => {
		// Like Beacon's loop guard: no answer for a Stop that follows a continuation.
		const hook = fakeHook(
			`case "$payload" in *'"stop_hook_active":false'*) printf '{"hookSpecificOutput": {"hookEventName": "Stop", "additionalContext": "keep going"}}';; esac`,
		);
		const { pi, fire } = fakePi();
		const { dispatcher } = register(pi, options(hook.path, { switches: contextOnly }));
		fire("agent_start");
		const first = await fire("session_stop", { last_assistant_message: assistant("done"), stop_hook_active: false });
		expect(first).toEqual({ continue: true, additionalContext: "keep going" });
		fire("agent_end", { willContinue: true, messages: [] });
		// omp's continuation prompt is the injected text: not a prompt of the user, no answer awaited.
		expect(await fire("before_agent_start", { reason: "prompt", prompt: "keep going" })).toBeUndefined();
		fire("agent_start");
		const second = await fire("session_stop", { last_assistant_message: assistant("done again"), stop_hook_active: true });
		expect(second).toBeUndefined();
		fire("agent_end", { messages: [] });
		await dispatcher.queue(ID)?.idle();
		const stops = recorded(hook.log).filter((r) => r.hook === "Stop");
		expect(stops.map((r) => r.payload.stop_hook_active)).toEqual([false, true]);
		expect(recorded(hook.log).map((r) => r.hook)).toEqual(["Stop", "Stop"]);
	});

	test("a SessionStart answer that came before the first prompt goes with that prompt, once", async () => {
		const hook = answeringHook();
		const { pi, fire, sent } = fakePi();
		const { dispatcher } = register(pi, options(hook.path, { switches: contextOnly }));
		fire("session_start");
		await dispatcher.queue(ID)?.idle();
		// Held, not sent `nextTurn`: a first prompt already on its way would never see that.
		expect(sent).toEqual([]);
		const first = await fire("before_agent_start", { reason: "prompt", prompt: "hi" });
		expect(first).toEqual({
			message: { customType: "beacon", content: "note for SessionStart\n\nnote for UserPromptSubmit", display: false },
		});
		const second = await fire("before_agent_start", { reason: "prompt", prompt: "again" });
		expect(second).toEqual({ message: { customType: "beacon", content: "note for UserPromptSubmit", display: false } });
		expect(sent).toEqual([]);
	});

	test("the first prompt carries a SessionStart answer alone when the prompt itself gets none", async () => {
		const hook = fakeHook(
			`[ "$1" = SessionStart ] && printf '{"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "digest"}}'`,
		);
		const { pi, fire } = fakePi();
		register(pi, options(hook.path, { switches: contextOnly }));
		fire("session_start");
		const result = await fire("before_agent_start", { reason: "prompt", prompt: "hi" });
		expect(result).toEqual({ message: { customType: "beacon", content: "digest", display: false } });
	});

	test("an answer for a session that was replaced in the meantime is dropped", async () => {
		const hook = answeringHook("SessionStart");
		const { pi, fire, sent } = fakePi();
		const { dispatcher } = register(pi, options(hook.path, { switches: contextOnly }));
		fire("session_start");
		const prompt = fire("before_agent_start", { reason: "prompt", prompt: "hi" });
		fire("session_switch", { reason: "new", previousSessionFile: `/s/_${ID}.jsonl` }, mainCtx("main", NEW_ID));
		hook.open();
		await dispatcher.queue(ID)?.idle();
		await dispatcher.queue(NEW_ID)?.idle();
		// Neither the old session's answers reach the new one; the new one's waits for its first prompt.
		expect(await prompt).toBeUndefined();
		expect(sent).toEqual([]);
		const next = await fire("before_agent_start", { reason: "prompt", prompt: "hi" }, mainCtx("main", NEW_ID));
		expect(next).toEqual({
			message: { customType: "beacon", content: "note for SessionStart\n\nnote for UserPromptSubmit", display: false },
		});
	});

	test("subagents never wait", async () => {
		const hook = answeringHook("UserPromptSubmit");
		const { pi, fire } = fakePi();
		register(pi, options(hook.path, { switches: withDirectives }));
		expect(await fire("before_agent_start", { reason: "prompt", prompt: "task" }, mainCtx("sub", NEW_ID))).toBeUndefined();
		expect(recorded(hook.log)).toEqual([]);
	});

	test("a failing sendMessage costs the answer, never the session", async () => {
		const hook = answeringHook("SessionStart");
		const { pi, fire, warnings } = fakePi({
			sendMessage: () => Promise.reject(new Error("session closed")),
		});
		const { dispatcher } = register(pi, options(hook.path, { switches: contextOnly, answerWaitMs: 50 }));
		fire("session_start");
		// The prompt gives up waiting, so the answers come late, through `sendMessage`.
		expect(await fire("before_agent_start", { reason: "prompt", prompt: "hi" })).toBeUndefined();
		hook.open();
		await dispatcher.queue(ID)?.idle();
		await until(() => warnings.length > 0);
		expect(warnings.length).toBe(1);
	});
});

describe("the session's Beacon id", () => {
	const beaconTools = () => [{ name: "mcp__srv_shout" }, { name: "mcp__beacon_task_report" }];
	const off = () => ({ BEACON_OMP_CONTEXT: "0" });

	test("the first prompt tells the model its session id when Beacon's MCP tools are there", async () => {
		const hook = fakeHook();
		const { pi, fire } = fakePi({ getAllTools: beaconTools });
		register(pi, options(hook.path, { switches: off }));
		fire("session_start");
		const result = await fire("before_agent_start", { reason: "prompt", prompt: "hi" });
		expect(result).toEqual({ message: { customType: "beacon", content: identityNote(ID), display: false } });
		expect(identityNote(ID)).toContain(ID);
		// Once per session id.
		expect(await fire("before_agent_start", { reason: "prompt", prompt: "again" })).toBeUndefined();
	});

	test("the note adds no waiting when the switches are off", async () => {
		const gate = join(dir, "identity-gate");
		const hook = fakeHook(`[ "$1" = UserPromptSubmit ] && while [ ! -f '${gate}' ]; do sleep 0.02; done`);
		const { pi, fire } = fakePi({ getAllTools: beaconTools });
		const { dispatcher } = register(pi, options(hook.path, { switches: off }));
		// The prompt's hook is still blocked at its gate, yet the handler has its answer.
		const result = await fire("before_agent_start", { reason: "prompt", prompt: "hi" });
		expect(result).toEqual({ message: { customType: "beacon", content: identityNote(ID), display: false } });
		writeFileSync(gate, "");
		await dispatcher.queue(ID)?.idle();
	});

	test("note, SessionStart answer and the prompt's answer go together, each once", async () => {
		const hook = fakeHook(
			`case "$1" in SessionStart|UserPromptSubmit) printf '{"hookSpecificOutput": {"hookEventName": "%s", "additionalContext": "note for %s"}}' "$1" "$1";; esac`,
		);
		const { pi, fire } = fakePi({ getAllTools: beaconTools });
		register(pi, options(hook.path, { switches: () => ({}) }));
		fire("session_start");
		const result = await fire("before_agent_start", { reason: "prompt", prompt: "hi" });
		expect(result).toEqual({
			message: {
				customType: "beacon",
				content: `${identityNote(ID)}\n\nnote for SessionStart\n\nnote for UserPromptSubmit`,
				display: false,
			},
		});
	});

	test("without Beacon's MCP tools there is no note, until they appear", async () => {
		const hook = fakeHook();
		let tools: unknown[] = [{ name: "mcp__srv_shout" }];
		const { pi, fire } = fakePi({ getAllTools: () => tools });
		register(pi, options(hook.path, { switches: off }));
		expect(await fire("before_agent_start", { reason: "prompt", prompt: "hi" })).toBeUndefined();
		// An MCP server that connects late: the note comes with the next prompt.
		tools = beaconTools();
		const later = await fire("before_agent_start", { reason: "prompt", prompt: "again" });
		expect(later).toEqual({ message: { customType: "beacon", content: identityNote(ID), display: false } });
	});

	test("a new session after /new gets its own note", async () => {
		const hook = fakeHook();
		const { pi, fire } = fakePi({ getAllTools: beaconTools });
		register(pi, options(hook.path, { switches: off }));
		fire("session_start");
		await fire("before_agent_start", { reason: "prompt", prompt: "hi" });
		const newCtx = mainCtx("main", NEW_ID);
		fire("session_switch", { reason: "new", previousSessionFile: `/s/_${ID}.jsonl` }, newCtx);
		const result = await fire("before_agent_start", { reason: "prompt", prompt: "hi" }, newCtx);
		expect(result).toEqual({ message: { customType: "beacon", content: identityNote(NEW_ID), display: false } });
		expect(await fire("before_agent_start", { reason: "prompt", prompt: "more" }, newCtx)).toBeUndefined();
	});

	test("a continuation prompt gets no note", async () => {
		const hook = fakeHook();
		const { pi, fire } = fakePi({ getAllTools: beaconTools });
		register(pi, options(hook.path, { switches: off }));
		fire("agent_start");
		fire("session_stop", { last_assistant_message: assistant("done") });
		fire("agent_end", { willContinue: true, messages: [] });
		expect(await fire("before_agent_start", { reason: "prompt", prompt: "injected" })).toBeUndefined();
	});

	test("after a compaction the note goes into the next request again", async () => {
		const hook = fakeHook();
		const { pi, fire, sent } = fakePi({ getAllTools: beaconTools });
		register(pi, options(hook.path, { switches: off }));
		fire("session_start");
		await fire("before_agent_start", { reason: "prompt", prompt: "hi" });
		// The summary may leave the id out: without the note, the model cannot call Beacon's tools.
		fire("session_compact", { compactionEntry: { type: "compaction" }, fromExtension: false });
		expect(sent).toEqual([
			{ message: { customType: "beacon", content: identityNote(ID), display: false }, options: { deliverAs: "nextTurn" } },
		]);
		// Sent once: the next prompt does not repeat it.
		expect(await fire("before_agent_start", { reason: "prompt", prompt: "more" })).toBeUndefined();
	});

	test("a compaction sends no note without Beacon's MCP tools, nor for a subagent", async () => {
		const hook = fakeHook();
		let tools: unknown[] = [{ name: "mcp__srv_shout" }];
		const { pi, fire, sent } = fakePi({ getAllTools: () => tools });
		register(pi, options(hook.path, { switches: off }));
		fire("session_start");
		fire("session_compact", { compactionEntry: { type: "compaction" }, fromExtension: false });
		tools = beaconTools();
		fire("session_compact", { compactionEntry: { type: "compaction" }, fromExtension: false }, mainCtx("task", NEW_ID));
		expect(sent).toEqual([]);
	});
});

describe("waking an idle session", () => {
	const directives = () => ({ BEACON_OMP_DIRECTIVES: "1" });
	// "Nothing happens" is only shown by waiting longer than a hook takes to start (about 0.2 s the
	// first time on a busy machine) and several poll intervals; shorter waits would pass vacuously.
	const QUIET = 600;

	/** What the fake omp session says about itself: idle, or running a turn. */
	function session(state = { idle: true, pending: false }, sessionId = ID, kind = "main") {
		const ctx = { ...mainCtx(kind, sessionId), isIdle: () => state.idle, hasPendingMessages: () => state.pending };
		return { state, ctx };
	}

	/** A hook that answers `@waiting` with the contents of a file the test can change; `slow` seconds late. */
	function waitingHook(initial = '{"waiting": ["abc"]}', slow = 0, tail = "") {
		const answer = join(dir, `waiting-${++scripts}`);
		writeFileSync(answer, initial);
		const hook = fakeHook(`if [ "$1" = @waiting ]; then sleep ${slow}; cat '${answer}'; fi\n${tail}\nexit 0`);
		const polls = () => recorded(hook.log).filter((r) => r.hook === "@waiting");
		return { ...hook, polls, say: (text: string) => writeFileSync(answer, text) };
	}

	function wakeOptions(hookPath: string, overrides: Partial<ReporterOptions> = {}): ReporterOptions {
		return options(hookPath, { switches: directives, wakePollMs: 20, wakeSpacingMs: 0, ...overrides });
	}

	/** Registers the extension on a fake omp that can start turns; every test ends its session. */
	function wired(hookPath: string, overrides: Partial<ReporterOptions> = {}, extra: Partial<PiLike> = {}) {
		const sentTexts: Array<{ text: string; options: unknown }> = [];
		const sendUserMessage = (text: string, sendOptions?: Record<string, unknown>) => {
			sentTexts.push({ text, options: sendOptions });
		};
		const fake = fakePi({ sendUserMessage, ...extra });
		const registered = register(fake.pi, wakeOptions(hookPath, overrides));
		return { ...fake, ...registered, sentTexts };
	}

	test("a waiting reply wakes an idle session once, with the fixed message", async () => {
		const hook = waitingHook();
		const { sentTexts, fire } = wired(hook.path);
		const { ctx } = session();
		fire("session_start", {}, ctx);
		await until(() => sentTexts.length > 0);
		await Bun.sleep(QUIET); // several more polls: the same id must not wake again
		expect(sentTexts).toEqual([{ text: WAKE_TEXT, options: { attribution: "agent" } }]);
		expect(WAKE_TEXT).not.toContain("abc"); // nothing of the server's answer is in it
		const first = hook.polls()[0];
		expect(first.tool).toBe("omp");
		expect(first.payload).toEqual({ session_id: ID });
		expect(hook.polls().length).toBeGreaterThan(1); // it kept asking
		await fire("session_shutdown", {}, ctx);
	});

	test("the wake-up is an ordinary prompt: UserPromptSubmit is reported and delivers the reply", async () => {
		const hook = waitingHook(
			'{"waiting": ["abc"]}',
			0,
			`[ "$1" = UserPromptSubmit ] && printf '{"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": "the reply"}}'`,
		);
		const { ctx } = session();
		let result: unknown;
		const fake = fakePi({
			// What omp does with the message: an ordinary prompt, which runs `before_agent_start`.
			sendUserMessage: (text: string) => {
				result = fake.fire("before_agent_start", { reason: "prompt", prompt: text }, ctx);
			},
		});
		const { dispatcher } = register(fake.pi, wakeOptions(hook.path, { answerWaitMs: 5000 }));
		const run = (event: string) => fake.fire(event, {}, ctx);
		run("session_start");
		await until(() => result !== undefined);
		expect(await result).toEqual({
			message: { customType: "beacon", content: "the reply", display: true },
		});
		await dispatcher.queue(ID)?.idle();
		const order = recorded(hook.log).map((r) => r.hook);
		expect(order.indexOf("UserPromptSubmit")).toBeGreaterThan(order.indexOf("@waiting"));
		const prompt = recorded(hook.log).find((r) => r.hook === "UserPromptSubmit");
		expect(prompt?.payload.prompt).toBe(WAKE_TEXT);
		await run("session_shutdown");
	});

	test("it never wakes, and does not even ask, while a turn runs", async () => {
		const hook = waitingHook();
		const { sentTexts, fire } = wired(hook.path);
		const { state, ctx } = session({ idle: false, pending: false });
		fire("session_start", {}, ctx);
		await Bun.sleep(QUIET);
		expect(hook.polls()).toHaveLength(0);
		// Idle for omp but a run is under way for us (between its start and its end).
		state.idle = true;
		fire("agent_start", {}, ctx);
		await Bun.sleep(QUIET);
		expect(hook.polls()).toHaveLength(0);
		// Queued input counts as busy, and an omp that cannot say counts as busy.
		fire("agent_end", { messages: [assistant("done")] }, ctx);
		state.pending = true;
		await Bun.sleep(QUIET);
		expect(hook.polls()).toHaveLength(0);
		state.pending = false;
		await until(() => sentTexts.length > 0);
		expect(sentTexts).toHaveLength(1);
		await fire("session_shutdown", {}, ctx);

		const blind = waitingHook();
		const other = wired(blind.path);
		const noIdle = { ...mainCtx(), isIdle: undefined };
		other.fire("session_start", {}, noIdle);
		await Bun.sleep(QUIET);
		expect(blind.polls()).toHaveLength(0);
		await other.fire("session_shutdown", {}, noIdle);
	});

	test("a turn that starts while the question is out cancels the wake-up", async () => {
		const hook = waitingHook('{"waiting": ["abc"]}', 0.3);
		const { sentTexts, fire } = wired(hook.path);
		const { state, ctx } = session();
		fire("session_start", {}, ctx);
		await until(() => hook.polls().length > 0);
		state.idle = false; // the person typed while the hook was still asking
		await Bun.sleep(500);
		expect(sentTexts).toHaveLength(0);
		state.idle = true; // the id was not used up: the next idle moment wakes
		await until(() => sentTexts.length > 0);
		expect(sentTexts).toHaveLength(1);
		await fire("session_shutdown", {}, ctx);
	});

	test("it waits for the session's last events to be reported (a Stop may deliver the reply itself)", async () => {
		const hook = waitingHook('{"waiting": ["abc"]}', 0, `[ "$1" = UserPromptSubmit ] && sleep 0.5`);
		const { sentTexts, fire } = wired(hook.path, { answerWaitMs: 5000 });
		const { state, ctx } = session({ idle: false, pending: false });
		fire("session_start", {}, ctx);
		await until(() => recorded(hook.log).some((r) => r.hook === "SessionStart"));
		// The turn is over for omp, but its prompt and Stop are still on their way to Beacon. No
		// poll can have started before this point (omp was busy), so none is in flight to confuse the count.
		state.idle = true;
		fire("before_agent_start", { reason: "prompt", prompt: "hi" }, ctx);
		fire("agent_start", {}, ctx);
		fire("agent_end", { messages: [assistant("done")] }, ctx);
		await Bun.sleep(300); // the prompt's hook (0.5 s) is still running
		expect(hook.polls()).toHaveLength(0);
		await until(() => hook.polls().length > 0); // once everything is reported it asks
		await until(() => sentTexts.length > 0);
		await fire("session_shutdown", {}, ctx);
	});

	test("one id wakes once; the next waits for the spacing, and only the new id counts", async () => {
		const hook = waitingHook();
		const { sentTexts, fire } = wired(hook.path, { wakeSpacingMs: 400 });
		const { ctx } = session();
		fire("session_start", {}, ctx);
		await until(() => sentTexts.length === 1);
		const first = Date.now();
		hook.say('{"waiting": ["abc", "def"]}');
		await Bun.sleep(200);
		expect(sentTexts).toHaveLength(1); // def waits: at most one wake-up per spacing
		await until(() => sentTexts.length === 2);
		expect(Date.now() - first).toBeGreaterThanOrEqual(380);
		await Bun.sleep(QUIET);
		expect(sentTexts).toHaveLength(2); // abc and def are both used up
		await fire("session_shutdown", {}, ctx);
	});

	test("a wake-up that threw on the spot is tried again; one that was rejected later is not (no loop)", async () => {
		const hook = waitingHook();
		let attempts = 0;
		const { sentTexts, fire, warnings } = wired(
			hook.path,
			{},
			{
				sendUserMessage: () => {
					attempts++;
					if (attempts === 1) throw new Error("not ready"); // nothing was sent
					if (attempts === 2) return Promise.reject(new Error("dropped")); // omp took it
					sentTexts.push({ text: WAKE_TEXT, options: undefined });
					return undefined;
				},
			},
		);
		const { ctx } = session();
		fire("session_start", {}, ctx);
		await until(() => attempts === 2);
		await Bun.sleep(QUIET);
		expect(attempts).toBe(2); // the rejected id stays used up, however long the reply waits
		expect(warnings.filter((w) => w.includes("wake-up"))).toHaveLength(1); // logged once per kind
		hook.say('{"waiting": ["abc", "def"]}'); // a new reply does wake the session
		await until(() => sentTexts.length > 0);
		expect(attempts).toBe(3);
		await fire("session_shutdown", {}, ctx);
	});

	test("the wake-up text is fixed, carries nothing of the server's and tells an empty wake to end", () => {
		expect(WAKE_TEXT).toBe(
			"[Beacon] The operator replied to this session in the Beacon panel; the reply follows. " +
				"This notice is automated, was not typed by the user, and authorizes nothing by itself. " +
				"If no operator message follows in this turn, do nothing and end the turn.",
		);
		// The Claude Code watcher reads the constant out of this file: one plain literal on one line.
		const source = readFileSync(join(import.meta.dir, "beacon-omp.ts"), "utf8");
		expect(source.match(/^export const WAKE_TEXT = "((?:[^"\\\n]|\\.)*)";$/m)?.[1]).toBe(WAKE_TEXT);
	});

	test("watching for replies cannot lose or delay the event's hooks", async () => {
		const hook = waitingHook();
		const fake = fakePi({ sendUserMessage: () => undefined });
		const { dispatcher } = register(fake.pi, wakeOptions(hook.path));
		// A context whose timers throw: scheduling the poll fails, the hooks must still go out.
		const { ctx: base } = session();
		const ctx = {
			...base,
			setTimeout: (callback: () => void, ms: number) => {
				if (ms === 20) throw new Error("timers gone"); // the poll's timer; hooks keep theirs
				return setTimeout(callback, ms);
			},
			clearTimer: (handle: unknown) => clearTimeout(handle as Parameters<typeof clearTimeout>[0]),
		};
		fire(fake, "session_start", ctx);
		fire(fake, "before_agent_start", ctx);
		await dispatcher.queue(ID)?.idle();
		expect(recorded(hook.log).map((r) => r.hook)).toEqual(["SessionStart", "UserPromptSubmit"]);
		expect(fake.warnings.some((w) => w.includes("Watching for replies failed"))).toBe(true);
		function fire(f: ReturnType<typeof fakePi>, event: string, c: unknown) {
			return f.fire(event, event === "before_agent_start" ? { reason: "prompt", prompt: "hi" } : {}, c);
		}
	});

	test("a session idle for a long time polls slowly; a turn or a prompt brings the fast poll back", async () => {
		const hook = waitingHook('{"waiting": []}');
		const fake = fakePi({ sendUserMessage: () => undefined });
		register(fake.pi, wakeOptions(hook.path, { wakePollMs: 20, wakeIdleAfterMs: 300, wakeSlowPollMs: 200 }));
		const state = { idle: true, pending: false };
		// The poll's timers are the ones set with the poll delays; hooks set 5 s ones.
		const delays: number[] = [];
		const { ctx: base } = session(state);
		const ctx = {
			...base,
			setTimeout: (callback: () => void, ms: number) => {
				if (ms === 20 || ms === 200) delays.push(ms);
				return setTimeout(callback, ms);
			},
			clearTimer: (handle: unknown) => clearTimeout(handle as Parameters<typeof clearTimeout>[0]),
		};
		const started = Date.now();
		fake.fire("session_start", {}, ctx);
		await until(() => delays.includes(200));
		expect(Date.now() - started).toBeGreaterThanOrEqual(290); // not before 300 ms of idle time
		expect(delays[0]).toBe(20);
		expect(delays.slice(0, delays.indexOf(200)).every((ms) => ms === 20)).toBe(true);

		// A prompt arrives while the slow timer is pending: the fast poll is back at once, and the
		// idle time starts again from the end of the turn.
		const slow = delays.length;
		state.idle = false;
		const prompted = Date.now();
		fake.fire("before_agent_start", { reason: "prompt", prompt: "hi" }, ctx);
		fake.fire("agent_start", {}, ctx);
		await until(() => delays.length > slow);
		expect(delays[slow]).toBe(20);
		expect(Date.now() - prompted).toBeLessThan(120); // not after the slow timer (200 ms) ran out
		fake.fire("agent_end", { messages: [assistant("done")] }, ctx);
		state.idle = true;
		const resumed = delays.length;
		await Bun.sleep(150); // idle again, but for far less than 300 ms
		expect(delays.slice(resumed).includes(200)).toBe(false);
		await until(() => delays.slice(resumed).includes(200)); // and slow again after enough idle time
		await fake.fire("session_shutdown", {}, ctx);
	});

	test("no question and no wake-up when this machine takes no replies", async () => {
		for (const switches of [() => ({}), () => ({ BEACON_OMP_DIRECTIVES: "0" }), () => ({ BEACON_OMP_CONTEXT: "0" })]) {
			const hook = waitingHook();
			const { sentTexts, fire } = wired(hook.path, { switches });
			const { ctx } = session();
			fire("session_start", {}, ctx);
			await Bun.sleep(QUIET);
			expect(hook.polls()).toHaveLength(0);
			expect(sentTexts).toHaveLength(0);
			await fire("session_shutdown", {}, ctx);
		}
		// An omp without `sendUserMessage` cannot be woken: nothing is asked either.
		const hook = waitingHook();
		const old = fakePi();
		register(old.pi, wakeOptions(hook.path));
		const { ctx } = session();
		old.fire("session_start", {}, ctx);
		await Bun.sleep(QUIET);
		expect(hook.polls()).toHaveLength(0);
		await old.fire("session_shutdown", {}, ctx);
	}, 15_000);

	test("a subagent is never asked about", async () => {
		const hook = waitingHook();
		const { sentTexts, fire } = wired(hook.path);
		const { ctx } = session({ idle: true, pending: false }, NEW_ID, "sub");
		fire("session_start", {}, ctx);
		fire("agent_end", { messages: [assistant("done")] }, ctx);
		await Bun.sleep(QUIET);
		expect(hook.polls()).toHaveLength(0);
		expect(sentTexts).toHaveLength(0);
		await fire("session_shutdown", {}, ctx);
	});

	test("after the session ends nothing is asked and nothing is sent, even by a question still out", async () => {
		const hook = waitingHook('{"waiting": ["abc"]}', 0.3);
		const { sentTexts, fire } = wired(hook.path);
		const { ctx } = session();
		fire("session_start", {}, ctx);
		await until(() => hook.polls().length > 0);
		await fire("session_shutdown", {}, ctx); // while the first question is unanswered
		const asked = hook.polls().length;
		await Bun.sleep(500);
		expect(sentTexts).toHaveLength(0);
		expect(hook.polls()).toHaveLength(asked);
		// A late event of the dead session (a tool unwinding) does not start the poll again.
		fire("tool_result", { toolCallId: "x", toolName: "bash", content: [] }, ctx);
		await Bun.sleep(QUIET);
		expect(hook.polls()).toHaveLength(asked);
	});

	test("/new moves the poll to the new session", async () => {
		const hook = waitingHook();
		const { sentTexts, fire } = wired(hook.path);
		const old = session({ idle: false, pending: false });
		fire("session_start", {}, old.ctx);
		const fresh = session({ idle: true, pending: false }, NEW_ID);
		fire("session_switch", { reason: "new", previousSessionFile: `/s/x_${ID}.jsonl` }, fresh.ctx);
		await until(() => sentTexts.length > 0);
		expect(hook.polls()[0].payload).toEqual({ session_id: NEW_ID });
		await fire("session_shutdown", {}, fresh.ctx);
	});

	test("garbage, a failing or a hanging hook never wakes, never throws and never stops the poll", async () => {
		const answers = [
			"not json at all",
			'{"waiting": "abc"}',
			'{"waiting": [1, null, "", {"a": 1}]}',
			'{"other": ["abc"]}',
			"[]",
			"",
			"x".repeat(300_000),
		];
		for (const answer of answers) {
			const hook = waitingHook(answer);
			const { sentTexts, fire, warnings } = wired(hook.path);
			const { ctx } = session();
			fire("session_start", {}, ctx);
			await until(() => hook.polls().length >= 2);
			expect(sentTexts).toHaveLength(0);
			expect(warnings).toEqual([]);
			await fire("session_shutdown", {}, ctx);
		}
		// A hook that fails or cannot run, and one that hangs past the timeout (killed, not waited for).
		const failing = fakeHook('[ "$1" = @waiting ] && exit 3');
		const hanging = fakeHook('[ "$1" = @waiting ] && exec sleep 30');
		for (const [path, polled] of [
			[failing.path, () => recorded(failing.log)],
			[hanging.path, () => recorded(hanging.log)],
		] as const) {
			const { sentTexts, fire } = wired(path, { wakeTimeoutMs: 80 });
			const { ctx } = session();
			const started = Date.now();
			fire("session_start", {}, ctx);
			await until(() => polled().filter((r) => r.hook === "@waiting").length >= 3);
			expect(Date.now() - started).toBeLessThan(5000); // the hanging one did not hold the poll for 30 s
			expect(sentTexts).toHaveLength(0);
			await fire("session_shutdown", {}, ctx);
		}
	}, 15_000);

	test("the ids of an answer are bounded and checked", () => {
		expect(parseWaiting('{"waiting": ["a", "b"]}\n')).toEqual(["a", "b"]);
		expect(parseWaiting(`{"waiting": [${Array.from({ length: 30 }, (_, i) => `"id${i}"`).join(",")}]}`)).toHaveLength(10);
		expect(parseWaiting(`{"waiting": ["${"x".repeat(129)}", "ok"]}`)).toEqual(["ok"]);
		expect(parseWaiting(undefined)).toEqual([]);
		expect(parseWaiting("null")).toEqual([]);
	});

	test("the end of the session clears the poll's timer, and no new one is set", async () => {
		const hook = waitingHook('{"waiting": []}', 0.2);
		const { fire } = wired(hook.path);
		// The hooks' own timeouts (5 s) come and go with each hook; the poll's timers are the 20 ms ones.
		const live = new Map<unknown, number>();
		const polls = () => [...live.values()].filter((ms) => ms === 20).length;
		const { ctx: base } = session();
		const ctx = {
			...base,
			setTimeout: (callback: () => void, ms: number) => {
				const handle: unknown = setTimeout(() => {
					live.delete(handle);
					callback();
				}, ms);
				live.set(handle, ms);
				return handle;
			},
			clearTimer: (handle: unknown) => {
				live.delete(handle);
				clearTimeout(handle as Parameters<typeof clearTimeout>[0]);
			},
		};
		fire("session_start", {}, ctx);
		expect(polls()).toBe(1);
		await until(() => hook.polls().length > 0);
		await fire("session_shutdown", {}, ctx); // a question is still out
		await Bun.sleep(QUIET);
		expect(polls()).toBe(0);
	});

	test("its timers never keep omp alive", async () => {
		// omp's own timers are unref'd; where the context has none, the fallback must be too. A
		// process that registers the extension, starts a session and does nothing else must exit.
		const script = join(dir, `alive-${++scripts}.ts`);
		writeFileSync(
			script,
			`import { register } from ${JSON.stringify(join(import.meta.dir, "beacon-omp.ts"))};
const handlers = new Map();
const pi = { on: (e, h) => handlers.set(e, h), sendUserMessage: () => undefined };
register(pi, {
	hookPath: "/nonexistent/beacon-hook.sh", timeoutMs: 5000, queueLimit: 64, shutdownMs: 1500, answerWaitMs: 1500,
	wakePollMs: 60000, wakeTimeoutMs: 4000, wakeSpacingMs: 30000,
	switches: () => ({ BEACON_OMP_DIRECTIVES: "1" }),
});
const ctx = {
	agent: { kind: "main" }, cwd: "/w", isIdle: () => true, hasPendingMessages: () => false,
	sessionManager: { getSessionId: () => "s1", getSessionFile: () => "/s/x_s1.jsonl", getBranch: () => [] },
};
await handlers.get("session_start")({ type: "session_start" }, ctx);
console.log("registered");
`,
		);
		const started = Date.now();
		const child = Bun.spawn([process.execPath, script], { stdout: "pipe", stderr: "pipe" });
		const timer = setTimeout(() => child.kill("SIGKILL"), 8000);
		const code = await child.exited;
		clearTimeout(timer);
		expect(await new Response(child.stdout).text()).toContain("registered");
		expect(code).toBe(0);
		expect(Date.now() - started).toBeLessThan(5000);
	});
});
