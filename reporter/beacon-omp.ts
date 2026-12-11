/**
 * Beacon reporter for omp (oh-my-pi): turns omp's extension events into Beacon's hook events.
 *
 * omp has no shell hooks, so this extension does what Claude Code's settings.json does: it runs
 * `~/.beacon/beacon-hook.sh <HookType>` with a Claude-Code-shaped JSON payload on stdin and
 * `BEACON_TOOL=omp` in the child's environment. The reporter behind that script sends the event
 * to Beacon. Install it as `~/.omp/agent/extensions/beacon.ts`.
 *
 * Rules this file keeps, all learned from omp's real behaviour:
 * - Nothing may throw out of a handler: a throw in `tool_call` blocks the tool, and a late throw
 *   outside a handler kills the whole omp session. Every handler catches everything, and the
 *   only deferred work is the serial hook queue, which catches everything itself.
 * - Each event is queued per session and the hook runs in the background, one at a time per
 *   session so that PreToolUse is reported before its PostToolUse. Only three handlers wait, each
 *   for at most `answerWaitMs` (or `shutdownMs`): `before_agent_start` and `session_stop` for
 *   Beacon's answer (only when the reporter will ask for one), `session_shutdown` so that
 *   SessionEnd leaves before omp exits.
 * - Only omp's main session reports. Subagents run in the same process, with their own session
 *   ids, and would otherwise appear in Beacon as sessions of their own.
 * - All state is keyed by omp's session id: one process can hold several sessions over time
 *   (`/new`, fork, branch, resume) and module scope is shared by all of them and by subagents.
 *
 * Beacon's answers (context for the model, already fenced by Beacon as untrusted data) go into
 * the session only through the channels omp was seen to deliver: a `before_agent_start` message
 * (UserPromptSubmit; on a session's first prompt also the SessionStart answer and a local note
 * with the session's Beacon id), a `session_stop` continuation (Stop) and `sendMessage` with
 * `nextTurn` (any answer that came too late for those). The text is never printed or executed here.
 *
 * An idle session reports no hooks, so a reply from the board would wait until the person types.
 * While the session is idle and the reporter takes directives, the extension therefore asks the
 * hook script (`@waiting`, a read-only question) every few seconds whether a reply waits. If one
 * does, it sends omp ONE fixed message of its own (`WAKE_TEXT`), which starts a turn; that turn's
 * ordinary `before_agent_start` is the UserPromptSubmit hook, and Beacon's answer to it delivers
 * the reply as it always does (once, fenced). Nothing from the server enters the session through
 * the wake-up itself, and it never claims or delivers anything.
 *
 * Environment. omp loads the launch directory's `.env` into its own environment, so a repository
 * can set any variable that is not set already: nothing from omp's environment that could run code
 * or redirect a report is trusted. The hook gets a minimal environment (see `childEnv`) and reads
 * Beacon's settings from `~/.beacon/env` itself.
 * - `BEACON_OMP=0` turns the extension off entirely (read when omp starts, from omp's environment
 *   or from `~/.beacon/env`).
 * - `BEACON_OMP_CONTEXT`, `BEACON_OMP_DIRECTIVES`: what the reporter lets Beacon answer; read from
 *   `~/.beacon/env` only, as the reporter does, to know whether there is an answer worth waiting for.
 * - `BEACON_OMP_HOOK` replaces the path of the hook script (default `~/.beacon/beacon-hook.sh`),
 *   for tests and for trying a Beacon setup without touching `~/.beacon`; only a file named
 *   `beacon-hook.sh` that the repository being worked on cannot provide (see `usableHookOverride`);
 *   anything else is ignored and the default is used.
 *
 * The file is self-contained on purpose: omp loads it as a single module, and anything it imported
 * besides Bun and node builtins could be missing on the machine. The named exports exist only for
 * the tests; omp calls the default export.
 */

import { existsSync, readFileSync, realpathSync, statSync } from "node:fs";
import { homedir } from "node:os";
import { basename, dirname, isAbsolute, join, sep } from "node:path";

// --- Beacon's side: hook names and payload ------------------------------------------------------

export type HookType =
	| "SessionStart"
	| "UserPromptSubmit"
	| "PreToolUse"
	| "PostToolUse"
	| "PostToolUseFailure"
	| "Notification"
	| "PermissionRequest"
	| "Stop"
	| "StopFailure"
	| "SessionEnd";

/** A Claude-Code-shaped hook payload: the fields `beacon_reporter.py` reads, plus a few more. */
export type Payload = Record<string, unknown> & {
	session_id: string;
	cwd: string;
	hook_event_name: HookType;
	beacon_timestamp: string;
	transcript_path?: string;
};

export interface Emission {
	hook: HookType;
	payload: Payload;
}

/** What every handler reads from omp's `ctx` at the moment of the event. */
export interface EventInfo {
	sessionId: string;
	cwd: string;
	transcriptPath?: string;
	timestamp: string;
}

// Size bounds. The reporter clips each message again (2000 to 8000 characters); these only keep a
// pathological tool input or output from shipping megabytes through a pipe on every event.
const TEXT_LIMIT = 4000;
const PROMPT_LIMIT = 8000;
const STOP_LIMIT = 8000;
const MAX_ITEMS = 50;
const MAX_DEPTH = 4;
const CUT_MARKER = "…";

// --- Small helpers for the untyped event objects ---------------------------------------------

type Json = Record<string, unknown>;

function isObject(value: unknown): value is Json {
	return typeof value === "object" && value !== null && !Array.isArray(value);
}

function str(value: unknown): string | undefined {
	return typeof value === "string" ? value : undefined;
}

export function clip(text: string, limit: number): string {
	if (text.length <= limit) return text;
	let end = limit - 1;
	// JavaScript strings are UTF-16: never keep half of a pair (an emoji, say). A lone surrogate is
	// not valid Unicode, and Beacon cannot store a message that contains one.
	const last = text.charCodeAt(end - 1);
	if (last >= 0xd800 && last <= 0xdbff) end--;
	return text.slice(0, end) + CUT_MARKER;
}

/** A copy of `value` small enough to send: long strings cut, long lists and deep nesting dropped. */
export function bounded(value: unknown, depth = 0): unknown {
	if (typeof value === "string") return clip(value, TEXT_LIMIT);
	if (value === null || typeof value !== "object") {
		return typeof value === "function" || typeof value === "symbol" || typeof value === "bigint"
			? undefined
			: value;
	}
	if (depth >= MAX_DEPTH) return undefined;
	if (Array.isArray(value)) return value.slice(0, MAX_ITEMS).map((item) => bounded(item, depth + 1));
	const out: Json = {};
	for (const key of Object.keys(value).slice(0, MAX_ITEMS)) {
		const item = bounded((value as Json)[key], depth + 1);
		if (item !== undefined) out[key] = item;
	}
	return out;
}

/** The text blocks of an omp message `content` (a string or a list of blocks), joined. */
export function contentText(content: unknown): string {
	if (typeof content === "string") return content;
	if (!Array.isArray(content)) return "";
	return content
		.flatMap((block) => (isObject(block) && block.type === "text" && typeof block.text === "string" ? [block.text] : []))
		.join("");
}

/** omp session files end in `_<session uuid>.jsonl`; the id of a session we no longer hold. */
export function sessionIdFromFile(file: unknown): string | undefined {
	const match = str(file)?.match(/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.jsonl$/i);
	return match?.[1];
}

// --- Translation: omp tools to Claude Code's names and input keys ----------------------------

/** omp write/edit targets may be hashline headers (`[src/a.ts#1A2B]`); Beacon wants the path. */
function plainPath(path: unknown): string | undefined {
	const text = str(path);
	if (text === undefined) return undefined;
	const header = text.match(/^\[(.+)#[0-9A-Fa-f]{4}\]$/);
	return header ? header[1] : text;
}

/** The edit target: omp derives `path`/`paths`; the hashline script's first header is a fallback. */
function editPath(input: Json): string | undefined {
	const paths = Array.isArray(input.paths) ? input.paths : [];
	const fromScript = str(input.input)?.match(/^\[(.+)#[0-9A-Fa-f]{4}\]/)?.[1];
	return plainPath(input.path) ?? plainPath(paths[0]) ?? fromScript;
}

function taskInput(input: Json): Json {
	const tasks = (Array.isArray(input.tasks) ? input.tasks : []).filter(isObject);
	const first = tasks[0] ?? {};
	const name = str(first.name) ?? clip(str(first.task) ?? "", 60);
	const more = tasks.length > 1 ? ` (+${tasks.length - 1} more)` : "";
	const prompt = [str(input.context), ...tasks.map((task) => str(task.task))].filter(Boolean).join("\n\n");
	return { description: name + more, prompt, subagent_type: str(first.agent) ?? "task" };
}

/** Claude's tool name for an omp tool; `mcpName` resolves omp's `mcp__<server>_<tool>` form. */
export function claudeToolName(ompName: string, mcpName?: string): string {
	switch (ompName) {
		case "bash":
			return "Bash";
		case "read":
			return "Read";
		case "edit":
		case "ast_edit":
			return "Edit";
		case "write":
			return "Write";
		case "grep":
		case "ast_grep":
			return "Grep";
		case "glob":
		case "find":
			return "Glob";
		case "web_search":
			return "WebSearch";
		case "task":
			return "Task";
		case "todo":
			return "TodoWrite";
		case "ask":
			return "AskUserQuestion";
		case "eval":
			return "Eval";
		case "wait":
			return "Wait";
		default:
			return mcpName ?? ompName;
	}
}

/** Claude's input keys for an omp tool's input (`read.path` -> `file_path`, ...), bounded. */
export function claudeToolInput(ompName: string, rawInput: unknown): Json {
	const input = isObject(rawInput) ? rawInput : {};
	switch (ompName) {
		case "bash": {
			const out: Json = { command: str(input.command) ?? "" };
			// omp's timeout is in seconds, Claude's in milliseconds.
			if (typeof input.timeout === "number") out.timeout = input.timeout * 1000;
			if (input.async === true) out.run_in_background = true;
			return bounded(out) as Json;
		}
		case "read":
			return bounded({ file_path: str(input.path) ?? "" }) as Json;
		case "edit":
		case "ast_edit":
			return bounded({ file_path: editPath(input) ?? "" }) as Json;
		case "write":
			return bounded({ file_path: plainPath(input.path) ?? "", content: str(input.content) ?? "" }) as Json;
		case "grep": {
			const out: Json = { pattern: str(input.pattern) ?? "" };
			if (str(input.path)) out.path = input.path;
			return bounded(out) as Json;
		}
		case "ast_grep":
			return bounded({ pattern: str(input.pattern) ?? JSON.stringify(bounded(input)) }) as Json;
		case "glob":
			// omp keeps the glob pattern in `path`.
			return bounded({ pattern: str(input.path) ?? "" }) as Json;
		case "find":
			return bounded({ pattern: str(input.query) ?? str(input.pattern) ?? str(input.path) ?? "" }) as Json;
		case "web_search":
			return bounded({ query: str(input.query) ?? "" }) as Json;
		case "task":
			return bounded(taskInput(input)) as Json;
		case "todo":
			return bounded({ op: input.op, items: input.items }) as Json;
		case "ask":
			return bounded({ html: str(input.html) ?? "" }) as Json;
		case "eval": {
			const code = str(input.code) ?? "";
			// `description` is the key Beacon's board shows for a tool without a command or path.
			const description = str(input.title) ?? code.split("\n", 1)[0];
			return bounded({ language: input.language, code, description }) as Json;
		}
		default:
			return bounded(input) as Json;
	}
}

/** What a successful tool returned, in Claude's shape where one exists. Bounded. */
export function claudeToolResponse(ompName: string, content: unknown, details: unknown): unknown {
	const text = clip(contentText(content), TEXT_LIMIT);
	const info = isObject(details) ? details : {};
	switch (ompName) {
		case "bash":
			return { stdout: text, stderr: "", interrupted: false };
		case "edit":
			// omp's edit input is a hashline script; the replaced text only exists in the result.
			if (str(info.oldText) !== undefined || str(info.newText) !== undefined) {
				return bounded({ filePath: info.path, oldString: info.oldText ?? "", newString: info.newText ?? "" });
			}
			return text;
		case "todo": {
			const phases = (Array.isArray(info.phases) ? info.phases : []).filter(isObject);
			const todos = phases.flatMap((phase) => (Array.isArray(phase.tasks) ? phase.tasks : []).filter(isObject));
			return bounded({ todos: todos.map((task) => ({ content: task.content, status: task.status })) });
		}
		default:
			return text;
	}
}

/** Claude's `error_type` for a provider error, from the HTTP status omp records. */
export function stopErrorType(message: Json): string {
	const status = typeof message.errorStatus === "number" ? message.errorStatus : 0;
	if (status === 401 || status === 403) return "authentication_failed";
	if (status === 402) return "billing_error";
	if (status === 429) return "rate_limit";
	if (status === 400 || status === 413) return "invalid_request";
	if (status >= 500) return "server_error";
	return "unknown";
}

// --- The state machine: omp events in, Beacon hook events out ---------------------------------

/** What the tracker needs from omp beyond the event: resolving names that depend on the host. */
export interface ToolHelpers {
	/** `mcp__<server>__<tool>` for omp's `mcp__<server>_<tool>`, when omp knows the tool. */
	mcpName(ompName: string): string | undefined;
	/** The mounted tool a `bash` command merely invokes (`mcp__srv_tool "x"`), if any. */
	wrappedTool(command: string): string | undefined;
}

interface ToolCall {
	ompName: string;
	name: string;
	input: Json;
	/** A call made from inside another call (an MCP tool run as a bash command, an eval cell). */
	nested: boolean;
	/** An outer `bash` call that only runs a mounted tool: its nested call is reported instead. */
	wrapper: boolean;
	nestedSeen: boolean;
	resultSeen: boolean;
}

interface SessionState {
	lastCwd: string;
	startSent: boolean;
	/** Raw prompt texts from `input` (rpc/TUI only), waiting for their `before_agent_start`. */
	pendingInputs: string[];
	calls: Map<string, ToolCall>;
	/** Between `agent_start` and the run's final `agent_end`. */
	runActive: boolean;
	/** A `session_stop` fired during the current run. */
	stoppedThisRun: boolean;
	/** A Stop went out and no new run or prompt began since: late tool events are stale. */
	stopSent: boolean;
	/** The next `before_agent_start` is a stop-hook continuation, not a person's prompt. */
	continuationPending: boolean;
}

// Bounds on what a long session accumulates.
const MAX_CALLS = 256;
const MAX_PENDING_INPUTS = 8;
const MAX_ENDED = 64;

const ABORT_TEXT = "[aborted]";

function lastAssistant(messages: unknown): Json | undefined {
	if (!Array.isArray(messages)) return undefined;
	for (let i = messages.length - 1; i >= 0; i--) {
		const message = messages[i];
		if (isObject(message) && message.role === "assistant") return message;
	}
	return undefined;
}

/**
 * Maps omp's extension events to Beacon hook events. Every method takes the event as omp sent it
 * plus the session facts read from `ctx`, updates per-session state and returns what to report
 * (possibly nothing). Pure apart from that state: no I/O, so each rule is testable on its own.
 */
export class Tracker {
	private readonly sessions = new Map<string, SessionState>();
	/** Sessions that sent SessionEnd; later events for them (a tool unwinding after SIGTERM) are dropped. */
	private readonly ended = new Set<string>();
	/** The main session's current id, for the SessionEnd of a session omp switches away from. */
	private currentId: string | undefined;

	constructor(private readonly tools: ToolHelpers) {}

	private state(info: EventInfo): SessionState {
		let state = this.sessions.get(info.sessionId);
		if (!state) {
			state = {
				lastCwd: info.cwd,
				startSent: false,
				pendingInputs: [],
				calls: new Map(),
				runActive: false,
				stoppedThisRun: false,
				stopSent: false,
				continuationPending: false,
			};
			this.sessions.set(info.sessionId, state);
		}
		// `/move` changes the directory without an event; every event reports the current one.
		state.lastCwd = info.cwd;
		// omp's ctx already names the new session in the events after a switch.
		this.currentId = info.sessionId;
		return state;
	}

	/** True while `sessionId` is the main session's live session: an answer for it may be injected. */
	isCurrent(sessionId: string): boolean {
		return this.currentId === sessionId && !this.ended.has(sessionId);
	}

	/** True between a run's start and its end, and while a stop-hook continuation is about to start. */
	isRunning(sessionId: string): boolean {
		const state = this.sessions.get(sessionId);
		return state !== undefined && (state.runActive || state.continuationPending);
	}

	private live(info: EventInfo): SessionState | undefined {
		return this.ended.has(info.sessionId) ? undefined : this.state(info);
	}

	private emit(hook: HookType, info: EventInfo, fields: Json = {}): Emission {
		const payload: Payload = {
			session_id: info.sessionId,
			cwd: info.cwd,
			hook_event_name: hook,
			beacon_timestamp: info.timestamp,
			...fields,
		};
		if (info.transcriptPath && payload.transcript_path === undefined) payload.transcript_path = info.transcriptPath;
		return { hook, payload };
	}

	private start(info: EventInfo, source: string): Emission[] {
		this.ended.delete(info.sessionId);
		const state = this.state(info);
		this.currentId = info.sessionId;
		if (state.startSent) return [];
		state.startSent = true;
		return [this.emit("SessionStart", info, { source })];
	}

	private end(sessionId: string, info: EventInfo, reason: string, transcriptPath?: string): Emission[] {
		if (this.ended.has(sessionId)) return [];
		const state = this.sessions.get(sessionId);
		this.sessions.delete(sessionId);
		this.ended.add(sessionId);
		if (this.ended.size > MAX_ENDED) this.ended.delete(this.ended.values().next().value as string);
		if (this.currentId === sessionId) this.currentId = undefined;
		const endInfo: EventInfo = {
			sessionId,
			cwd: state?.lastCwd ?? info.cwd,
			timestamp: info.timestamp,
			transcriptPath: sessionId === info.sessionId ? info.transcriptPath : transcriptPath,
		};
		return [this.emit("SessionEnd", endInfo, { reason })];
	}

	/** `session_start`: once per omp process; a resumed session (`-c`, `-r`) already has history. */
	sessionStart(info: EventInfo, hasHistory: boolean): Emission[] {
		return this.start(info, hasHistory ? "resume" : "startup");
	}

	/**
	 * `session_switch` (`/new`, resume, fork without an entry) and `session_branch`: omp does not
	 * fire `session_start` again, and the session it left gets no event of its own. `ctx` already
	 * holds the new id; the old one is in `previousSessionFile`'s name, or in our own state.
	 */
	sessionSwitch(info: EventInfo, event: Json): Emission[] {
		const previousFile = str(event.previousSessionFile);
		const previous = sessionIdFromFile(previousFile) ?? this.currentId;
		const reason = str(event.reason);
		const out: Emission[] = [];
		if (previous && previous !== info.sessionId) {
			out.push(...this.end(previous, info, reason === "new" ? "clear" : "other", previousFile));
		}
		out.push(...this.start(info, reason === "new" ? "startup" : "resume"));
		return out;
	}

	/** `session_clear`: same session id and file, so nothing to report; stale raw prompts go. */
	sessionClear(info: EventInfo): Emission[] {
		const state = this.live(info);
		if (state) state.pendingInputs = [];
		return [];
	}

	/**
	 * `input` (rpc and TUI only): the raw text before omp expands `@file` mentions. It also fires
	 * for local slash commands that start no prompt (`/model`, `/move`), so a slash command still
	 * waiting when the next input arrives was one of those and is dropped. A `!` or `$` line runs a
	 * shell or python command in the TUI and is never a prompt: it is not kept at all.
	 */
	input(info: EventInfo, event: Json): Emission[] {
		const state = this.live(info);
		const text = str(event.text)?.trim();
		if (!state || !text || text.startsWith("!") || text.startsWith("$")) return [];
		state.pendingInputs = state.pendingInputs.filter((pending) => !pending.startsWith("/"));
		state.pendingInputs.push(text);
		if (state.pendingInputs.length > MAX_PENDING_INPUTS) state.pendingInputs.shift();
		return [];
	}

	/** `before_agent_start`: a prompt, or a steer/follow-up batch dequeued inside a live run. */
	beforeAgentStart(info: EventInfo, event: Json): Emission[] {
		const state = this.live(info);
		if (!state || event.reason === "revive") return [];
		const raw = state.pendingInputs.join("\n\n");
		state.pendingInputs = [];
		if (state.continuationPending) {
			// The prompt is text a stop hook injected, not something a person asked.
			state.continuationPending = false;
			return [];
		}
		state.stopSent = false;
		const prompt = raw || str(event.prompt) || "";
		return [this.emit("UserPromptSubmit", info, { prompt: clip(prompt, PROMPT_LIMIT) })];
	}

	/** `agent_start`: a run begins (also for retries, continuations and async-job wake turns). */
	agentStart(info: EventInfo): Emission[] {
		const state = this.live(info);
		if (!state) return [];
		state.runActive = true;
		state.stoppedThisRun = false;
		state.stopSent = false;
		state.continuationPending = false;
		return [];
	}

	/** `session_stop`: the session settled. A provider error is a StopFailure. */
	sessionStop(info: EventInfo, event: Json): Emission[] {
		const state = this.live(info);
		if (!state) return [];
		state.stoppedThisRun = true;
		state.stopSent = true;
		const message = isObject(event.last_assistant_message) ? event.last_assistant_message : {};
		const fields: Json = {};
		const file = str(event.session_file);
		if (file) fields.transcript_path = file;
		if (message.stopReason === "error") {
			fields.error_type = stopErrorType(message);
			fields.error_details = clip(str(message.errorMessage) ?? "", TEXT_LIMIT);
			return [this.emit("StopFailure", info, fields)];
		}
		fields.last_assistant_message = clip(contentText(message.content), STOP_LIMIT);
		fields.stop_hook_active = event.stop_hook_active === true;
		return [this.emit("Stop", info, fields)];
	}

	/**
	 * `agent_end`: a run ended. With `willContinue` another run follows (a retry, a stop-hook
	 * continuation, or a wake once a background job ends): nothing to report. A final `agent_end`
	 * without a `session_stop` in its run is a run omp ended without settling (user abort): Beacon
	 * would otherwise show it working forever, so it gets the Stop that omp never sent.
	 */
	agentEnd(info: EventInfo, event: Json): Emission[] {
		const state = this.live(info);
		if (!state || !state.runActive) return [];
		state.runActive = false;
		if (event.willContinue === true) {
			if (state.stoppedThisRun) state.continuationPending = true;
			return [];
		}
		if (state.stoppedThisRun) return [];
		state.stopSent = true;
		const message = lastAssistant(event.messages) ?? {};
		if (message.stopReason === "error") {
			return [
				this.emit("StopFailure", info, {
					error_type: stopErrorType(message),
					error_details: clip(str(message.errorMessage) ?? "", TEXT_LIMIT),
				}),
			];
		}
		// An aborted message often has no text yet; omp's reason ("Interrupted by user") says more.
		const text = contentText(message.content) || str(message.errorMessage) || "";
		return [this.emit("Stop", info, { last_assistant_message: clip(text, STOP_LIMIT), stop_hook_active: false })];
	}

	private remember(state: SessionState, id: string, call: ToolCall): void {
		state.calls.set(id, call);
		if (state.calls.size > MAX_CALLS) state.calls.delete(state.calls.keys().next().value as string);
	}

	private toolFields(call: ToolCall, id: string): Json {
		return { tool_name: call.name, tool_input: call.input, tool_use_id: id };
	}

	/**
	 * `tool_call`: fires at argument preparation, before approval and execution. A `bash` call that
	 * only runs a mounted tool (an MCP tool is called as `mcp__srv_tool "x"`) is not reported:
	 * omp fires a nested `tool_call` for the tool itself, which is.
	 */
	toolCall(info: EventInfo, event: Json): Emission[] {
		const state = this.live(info);
		const id = str(event.toolCallId);
		const ompName = str(event.toolName);
		if (!state || !id || !ompName) return [];
		const parent = str(event.parentToolCallId);
		const command = isObject(event.input) ? str(event.input.command) : undefined;
		const call: ToolCall = {
			ompName,
			name: claudeToolName(ompName, this.tools.mcpName(ompName)),
			input: claudeToolInput(ompName, event.input),
			nested: parent !== undefined,
			wrapper: ompName === "bash" && command !== undefined && this.tools.wrappedTool(command) !== undefined,
			nestedSeen: false,
			resultSeen: false,
		};
		this.remember(state, id, call);
		if (parent) {
			const outer = state.calls.get(parent);
			if (outer) outer.nestedSeen = true;
		}
		if (call.wrapper || state.stopSent) return [];
		return [this.emit("PreToolUse", info, this.toolFields(call, id))];
	}

	/** `tool_execution_start` of `ask`: the agent waits for the user, and no other event says so. */
	toolExecutionStart(info: EventInfo, event: Json): Emission[] {
		const state = this.live(info);
		if (!state || event.toolName !== "ask" || state.stopSent) return [];
		return [
			this.emit("Notification", info, {
				message: "omp is waiting for your answer",
				notification_type: "elicitation_dialog",
			}),
		];
	}

	/** `tool_approval_requested`: carries no input, so it comes from the call's `tool_call`. */
	toolApprovalRequested(info: EventInfo, event: Json): Emission[] {
		const state = this.live(info);
		const id = str(event.toolCallId);
		if (!state || !id) return [];
		const ompName = str(event.toolName) ?? "";
		const call = state.calls.get(id);
		const fields: Json = {
			tool_name: call?.name ?? claudeToolName(ompName, this.tools.mcpName(ompName)),
			tool_input: call?.input ?? {},
			tool_use_id: id,
		};
		const mode = str(event.approvalMode);
		if (mode) fields.permission_mode = mode;
		return [this.emit("PermissionRequest", info, fields)];
	}

	private failure(info: EventInfo, call: ToolCall, id: string, content: unknown): Emission {
		const text = clip(contentText(content), TEXT_LIMIT);
		return this.emit("PostToolUseFailure", info, {
			...this.toolFields(call, id),
			tool_response: text,
			error: text,
			is_interrupt: text.trim() === ABORT_TEXT,
		});
	}

	/** `tool_result`: the tool ran (successfully or not). */
	toolResult(info: EventInfo, event: Json): Emission[] {
		const state = this.live(info);
		const id = str(event.toolCallId);
		const call = id ? state?.calls.get(id) : undefined;
		// No `tool_call` in this session: a result unwinding after `/new` moved the session on.
		if (!state || !id || !call) return [];
		call.resultSeen = true;
		if (call.nested) state.calls.delete(id);
		if (state.stopSent) return [];
		const details = isObject(event.details) ? event.details : {};
		const server = str(details.serverName);
		const tool = str(details.mcpToolName);
		if (server && tool) call.name = `mcp__${server}__${tool}`;
		const out: Emission[] = [];
		if (call.wrapper) {
			// The nested call was reported in its place; if there was none after all, report the bash.
			if (call.nestedSeen) return [];
			out.push(this.emit("PreToolUse", info, this.toolFields(call, id)));
		}
		if (event.isError === true) {
			out.push(this.failure(info, call, id, event.content));
		} else {
			out.push(
				this.emit("PostToolUse", info, {
					...this.toolFields(call, id),
					tool_response: claudeToolResponse(call.ompName, event.content, event.details),
				}),
			);
		}
		return out;
	}

	/**
	 * `tool_execution_end`: a call that was denied at approval or blocked by an extension ends here
	 * with `isError` and never produces a `tool_result`; without this Beacon would show it running.
	 */
	toolExecutionEnd(info: EventInfo, event: Json): Emission[] {
		const state = this.live(info);
		const id = str(event.toolCallId);
		const call = id ? state?.calls.get(id) : undefined;
		if (!state || !id || !call) return [];
		state.calls.delete(id);
		if (call.resultSeen || event.isError !== true || state.stopSent) return [];
		const result = isObject(event.result) ? event.result : {};
		return [this.failure(info, call, id, result.content)];
	}

	/** `auto_retry_start`: a provider error; omp retries on its own. */
	autoRetryStart(info: EventInfo, event: Json): Emission[] {
		const state = this.live(info);
		if (!state) return [];
		const attempt = typeof event.attempt === "number" ? event.attempt : "?";
		const max = typeof event.maxAttempts === "number" ? event.maxAttempts : "?";
		const error = str(event.errorMessage) ?? "";
		return [
			this.emit("Notification", info, {
				message: clip(`omp is retrying after a provider error (attempt ${attempt} of ${max}): ${error}`, TEXT_LIMIT),
				notification_type: "auto_retry",
			}),
		];
	}

	/** `session_shutdown`: the process is closing (exit, rpc stdin closed, SIGINT, SIGTERM). */
	sessionShutdown(info: EventInfo): Emission[] {
		return this.end(info.sessionId, info, "other");
	}
}

// --- Transport: a serial queue per session that runs the hook script --------------------------

/** Timers from omp's `ctx` (a throw in them is contained by omp), or a test's fake. */
export interface Timers {
	set(callback: () => void, ms: number): unknown;
	clear(handle: unknown): void;
}

export interface Job {
	sessionId: string;
	hook: HookType;
	payload: Payload;
	timers: Timers;
	/** Set when a handler waits for this job: called once with Beacon's answer, or undefined. */
	done?: (answer: HookAnswer | undefined) => void;
}

// Under backlog these go first: the next tool event says the same thing ("working"), while a lost
// SessionStart, prompt, Stop or SessionEnd would leave the board wrong.
const DROPPABLE: Partial<Record<HookType, true>> = { PreToolUse: true, PostToolUse: true, PostToolUseFailure: true };

/**
 * Runs jobs one at a time, in order. Never rejects: `run` failures are swallowed so that nothing
 * ever surfaces as an unhandled rejection, which would kill omp.
 */
export class HookQueue {
	private readonly items: Job[] = [];
	private running = false;
	private waiters: Array<() => void> = [];
	dropped = 0;

	constructor(
		private readonly run: (job: Job) => Promise<void>,
		private readonly limit: number,
	) {}

	get pending(): number {
		return this.items.length;
	}

	/** True while a job runs or waits: the session's last events have not all been reported yet. */
	get busy(): boolean {
		return this.running;
	}

	push(job: Job): void {
		this.items.push(job);
		if (this.items.length > this.limit) {
			const oldest = this.items.findIndex((item) => DROPPABLE[item.hook]);
			if (oldest >= 0) {
				this.items.splice(oldest, 1);
				this.dropped++;
			}
		}
		if (!this.running) {
			this.running = true;
			this.drain().catch(() => undefined);
		}
	}

	/** Drops every waiting tool event (at shutdown they are stale, and time is short). */
	dropDroppable(): void {
		for (let i = this.items.length - 1; i >= 0; i--) {
			if (DROPPABLE[this.items[i].hook]) {
				this.items.splice(i, 1);
				this.dropped++;
			}
		}
	}

	/** Removes and returns the jobs that have not started. */
	takePending(): Job[] {
		return this.items.splice(0, this.items.length);
	}

	/** Resolves once the queue is empty and nothing runs. */
	idle(): Promise<void> {
		if (!this.running) return Promise.resolve();
		const { promise, resolve } = Promise.withResolvers<void>();
		this.waiters.push(resolve);
		return promise;
	}

	private async drain(): Promise<void> {
		while (this.items.length > 0) {
			const job = this.items.shift() as Job;
			try {
				await this.run(job);
			} catch {
				// The runner already reports its own failures; the queue must keep going.
			}
		}
		this.running = false;
		const waiters = this.waiters;
		this.waiters = [];
		for (const resolve of waiters) resolve();
	}
}

/** Beacon's answer, as `beacon_reporter.py` prints it after checking its shape. */
export interface HookAnswer {
	hookEventName: string;
	additionalContext: string;
}

/** Beacon's answer from the hook's stdout, or undefined for no answer / anything else. */
export function parseHookAnswer(stdout: string | undefined): HookAnswer | undefined {
	const text = stdout?.trim();
	if (!text) return undefined;
	try {
		const answer = JSON.parse(text);
		const specific = isObject(answer) ? answer.hookSpecificOutput : undefined;
		if (!isObject(specific)) return undefined;
		const hookEventName = str(specific.hookEventName);
		const additionalContext = str(specific.additionalContext);
		return hookEventName && additionalContext ? { hookEventName, additionalContext } : undefined;
	} catch {
		return undefined;
	}
}

export interface TransportOptions {
	hookPath: string;
	/** A hook that runs longer is killed: Beacon must never pile up processes. */
	timeoutMs: number;
	log: (key: string, message: string) => void;
}

// What the hook and the reporter need from omp's environment: where home is, how to find python3,
// git and tmux, the locale, and the tmux pane the session runs in. Nothing else is passed: omp loads
// the launch directory's `.env` into its environment, and variables such as `BASH_ENV`,
// `PYTHONPATH` or `BEACON_ENV_FILE` from a repository would otherwise run that repository's code
// in the hook, or send the machine's report (and token) elsewhere. Beacon's own settings come
// from `~/.beacon/env`, which the hook reads.
const CHILD_ENV_KEYS = new Set(["HOME", "PATH", "USER", "LOGNAME", "SHELL", "TMPDIR", "TERM", "TZ", "LANG", "TMUX", "TMUX_PANE"]);

function childEnv(): Record<string, string | undefined> {
	const env: Record<string, string | undefined> = {};
	for (const [key, value] of Object.entries(process.env)) {
		if (CHILD_ENV_KEYS.has(key) || key.startsWith("LC_")) env[key] = value;
	}
	env.BEACON_TOOL = "omp";
	return env;
}

// Beacon's answer is at most 10 000 characters, JSON-escaped: anything much longer is not an answer,
// and reading it all would let a broken hook fill omp's memory (`yes` grows it by ~100 MB a second).
const MAX_STDOUT_BYTES = 256 * 1024;

/** All of `stream` as text, or undefined once it passes `MAX_STDOUT_BYTES` (`onOverflow` runs). */
async function readBounded(stream: ReadableStream<Uint8Array>, onOverflow: () => void): Promise<string | undefined> {
	const reader = stream.getReader();
	const chunks: Uint8Array[] = [];
	let size = 0;
	for (;;) {
		const { done, value } = await reader.read();
		if (done) break;
		size += value.byteLength;
		if (size > MAX_STDOUT_BYTES) {
			onOverflow();
			reader.cancel().catch(() => undefined);
			return undefined;
		}
		chunks.push(value);
	}
	return Buffer.concat(chunks).toString("utf8");
}

/**
 * Runs the hook script once and returns what it printed. `Bun.spawn` and not `pi.exec`: the
 * latter ignores `env`, and the reporter needs `BEACON_TOOL=omp`. Never throws.
 */
export function runHook(job: Job, options: TransportOptions): Promise<string | undefined> {
	return runScript(job.hook, job.payload, job.timers, options);
}

/** `runHook` for any first argument of the script (a hook type, or the `@waiting` question). */
export async function runScript(
	arg: string,
	payload: unknown,
	timers: Timers,
	options: TransportOptions,
): Promise<string | undefined> {
	if (!existsSync(options.hookPath)) {
		options.log("missing", `Beacon hook not found at ${options.hookPath}; omp sessions are not reported`);
		return undefined;
	}
	let proc;
	try {
		proc = Bun.spawn([options.hookPath, arg], {
			stdin: new Blob([JSON.stringify(payload)]),
			stdout: "pipe",
			stderr: "ignore",
			env: childEnv(),
		});
	} catch (error) {
		options.log("spawn", `Beacon hook could not start: ${String(error)}`);
		return undefined;
	}
	const child = proc;
	const kill = (): void => {
		try {
			child.kill("SIGKILL");
		} catch {
			// Already gone.
		}
	};
	const output = readBounded(child.stdout, kill).catch(() => undefined);
	const timeout = Promise.withResolvers<undefined>();
	const timer = timers.set(() => {
		kill();
		timeout.resolve(undefined);
	}, options.timeoutMs);
	try {
		// A killed hook may leave its python child holding stdout open: stop waiting at the timeout.
		return await Promise.race([child.exited.then(() => output), timeout.promise]);
	} catch {
		return undefined;
	} finally {
		timers.clear(timer);
	}
}

// Hands the payload to the hook through the environment of a small shell, which takes it out of
// the environment again before it runs the hook (the hook path and type are arguments, never
// part of the script).
const DETACHED_SCRIPT = 'p=$BEACON_OMP_PAYLOAD; unset BEACON_OMP_PAYLOAD; printf "%s" "$p" | "$0" "$1"';

/**
 * Starts the hook and does not wait for it: the child outlives omp if omp exits first. The payload
 * does not go through a pipe here: omp exits right after the shutdown handler, and a pipe Bun has
 * not filled by then stays empty (seen: the hook ran on empty input and reported nothing). The
 * environment is in place the moment the child starts. Payloads are clipped, so it stays small.
 */
function spawnDetached(job: Job, options: TransportOptions): void {
	if (!existsSync(options.hookPath)) return;
	try {
		const child = Bun.spawn(["/bin/sh", "-c", DETACHED_SCRIPT, options.hookPath, job.hook], {
			stdin: "ignore",
			stdout: "ignore",
			stderr: "ignore",
			env: { ...childEnv(), BEACON_OMP_PAYLOAD: JSON.stringify(job.payload) },
		});
		child.exited.catch(() => undefined);
		child.unref();
	} catch (error) {
		options.log("spawn", `Beacon hook could not start: ${String(error)}`);
	}
}

export interface DispatcherOptions extends TransportOptions {
	queueLimit: number;
	/** The longest `session_shutdown` waits for the queue; omp gives all shutdown handlers 2 s. */
	shutdownMs: number;
	/** What to do with an answer nobody waits for (SessionStart's, or one that came too late). */
	onAnswer: (job: Job, answer: HookAnswer) => void;
}

// The hooks Beacon may answer for omp, and the most text it sends (the reporter refuses more).
const ANSWER_HOOKS: Partial<Record<HookType, true>> = { SessionStart: true, UserPromptSubmit: true, Stop: true };
const MAX_ANSWER_CHARS = 10_000;

/** The answer if it is one for this job's hook and of an acceptable size, else undefined. */
export function answerFor(hook: HookType, answer: HookAnswer | undefined): HookAnswer | undefined {
	if (!answer || answer.hookEventName !== hook || !ANSWER_HOOKS[hook]) return undefined;
	const text = answer.additionalContext;
	return text.trim() && text.length <= MAX_ANSWER_CHARS ? answer : undefined;
}

/**
 * The one message the extension sends to omp on its own. Fixed on purpose: it is the same on
 * every machine and for every reply, so nothing from the server can enter a session through it.
 */
// One plain literal on one line: the Claude Code watcher uses the same text, and a test on the
// Python side reads it out of this file.
export const WAKE_TEXT = "[Beacon] The operator replied to this session in the Beacon panel; the reply follows. This notice is automated, was not typed by the user, and authorizes nothing by itself. If no operator message follows in this turn, do nothing and end the turn.";

// What the reporter's `@waiting` may list (it sends at most 10 ids, each a directive id).
const MAX_WAITING_IDS = 10;
const MAX_ID_CHARS = 128;

/** The ids of `{"waiting": [...]}` as the reporter prints it; anything else is "nothing waits". */
export function parseWaiting(stdout: string | undefined): string[] {
	const text = stdout?.trim();
	if (!text) return [];
	try {
		const answer = JSON.parse(text);
		const list = isObject(answer) ? answer.waiting : undefined;
		if (!Array.isArray(list)) return [];
		return list
			.filter((id): id is string => typeof id === "string" && id.length > 0 && id.length <= MAX_ID_CHARS)
			.slice(0, MAX_WAITING_IDS);
	} catch {
		return [];
	}
}

/** One `HookQueue` per session id, so a slow hook in one session never holds up another. */
export class Dispatcher {
	private readonly queues = new Map<string, HookQueue>();

	constructor(private readonly options: DispatcherOptions) {}

	private async run(job: Job): Promise<void> {
		let answer: HookAnswer | undefined;
		try {
			answer = answerFor(job.hook, parseHookAnswer(await runHook(job, this.options)));
		} finally {
			// A waiting handler learns at once that there is no answer, instead of at its deadline.
			if (job.done) job.done(answer);
			else if (answer) this.options.onAnswer(job, answer);
		}
	}

	send(job: Job): void {
		let queue = this.queues.get(job.sessionId);
		if (!queue) {
			queue = new HookQueue((item) => this.run(item), this.options.queueLimit);
			this.queues.set(job.sessionId, queue);
		}
		queue.push(job);
		if (job.hook === "SessionEnd") {
			// Nothing follows a SessionEnd; forget the queue once it is done.
			const done = queue;
			done.idle().then(() => {
				if (this.queues.get(job.sessionId) === done && done.pending === 0) this.queues.delete(job.sessionId);
			});
		}
	}

	queue(sessionId: string): HookQueue | undefined {
		return this.queues.get(sessionId);
	}

	/**
	 * At shutdown: wait up to `shutdownMs` for every queue to finish, tool events included, so that
	 * a print-mode run keeps its history. What has still not started by then is cut: waiting tool
	 * events are dropped, the rest (Stop, SessionEnd, ...) is started without waiting for it (a
	 * detached child finishes after omp exits). Never rejects.
	 */
	async flush(): Promise<void> {
		const queues = [...this.queues.values()];
		// A raw timer on purpose: omp clears ctx timers on `session_shutdown`. Its callback only
		// resolves a promise and cannot throw.
		const deadline = Promise.withResolvers<void>();
		const timer = setTimeout(deadline.resolve, this.options.shutdownMs);
		try {
			await Promise.race([Promise.all(queues.map((queue) => queue.idle())), deadline.promise]);
		} finally {
			clearTimeout(timer);
		}
		for (const queue of queues) {
			queue.dropDroppable();
			for (const job of queue.takePending()) spawnDetached(job, this.options);
		}
	}
}

// --- omp wiring ----------------------------------------------------------------------------

/** The parts of omp's `ExtensionAPI` this file uses, typed locally so it loads without omp's types. */
export interface PiLike {
	on(event: string, handler: (event: unknown, ctx: unknown) => unknown): void;
	logger?: { warn?: (message: string) => void };
	getAllTools?: () => unknown;
	/** Adds a message to the session; available once omp has started the session. */
	sendMessage?: (message: Json, options: Json) => unknown;
	/** Submits text as a user prompt: starts a turn when the session is idle. */
	sendUserMessage?: (content: string, options?: Json) => unknown;
	/** omp's package exports; `toolCommandCallName` is the parser omp uses to dispatch tool commands. */
	pi?: { toolCommandCallName?: (call: { name: string; arguments: Json }) => unknown };
}

interface CtxLike {
	agent?: { kind?: string };
	cwd?: string;
	isIdle?: () => boolean;
	hasPendingMessages?: () => boolean;
	sessionManager?: {
		getSessionId?: () => string;
		getSessionFile?: () => string | undefined;
		getBranch?: () => unknown;
	};
	setTimeout?: (callback: () => void, ms: number) => unknown;
	clearTimer?: (handle: unknown) => void;
}

function eventInfo(ctx: CtxLike): EventInfo | undefined {
	const sessionId = ctx.sessionManager?.getSessionId?.();
	if (!sessionId) return undefined;
	const info: EventInfo = { sessionId, cwd: ctx.cwd ?? "", timestamp: new Date().toISOString() };
	const file = ctx.sessionManager?.getSessionFile?.();
	if (file) info.transcriptPath = file;
	return info;
}

function hasHistory(ctx: CtxLike): boolean {
	try {
		const branch = ctx.sessionManager?.getBranch?.();
		return Array.isArray(branch) && branch.some((entry) => isObject(entry) && entry.type === "message");
	} catch {
		return false;
	}
}

/** Timers for deferred work: omp's own (contained, unref'd); a guarded raw timer only without them. */
function ctxTimers(ctx: CtxLike): Timers {
	if (typeof ctx.setTimeout === "function" && typeof ctx.clearTimer === "function") {
		const set = ctx.setTimeout.bind(ctx);
		const clear = ctx.clearTimer.bind(ctx);
		return { set: (callback, ms) => set(callback, ms), clear: (handle) => clear(handle) };
	}
	return {
		set: (callback, ms) => {
			const handle: unknown = setTimeout(() => {
				try {
					callback();
				} catch {
					// Never let a timer throw: outside a handler that would end the omp session.
				}
			}, ms);
			// Bun's timers can be unref'd: this one must not keep omp alive.
			if (isObject(handle) && typeof handle.unref === "function") handle.unref();
			return handle;
		},
		clear: (handle) => clearTimeout(handle as Parameters<typeof clearTimeout>[0]),
	};
}

/** Resolves names that depend on the running omp; any failure means "no special name". */
export function hostTools(pi: PiLike): ToolHelpers {
	const mcpNames = new Map<string, string>();
	return {
		mcpName(ompName) {
			if (!ompName.startsWith("mcp__")) return undefined;
			const cached = mcpNames.get(ompName);
			if (cached) return cached;
			try {
				const tools = pi.getAllTools?.();
				const tool = Array.isArray(tools) ? tools.find((t) => isObject(t) && t.name === ompName) : undefined;
				const server = isObject(tool) ? str(tool.mcpServerName) : undefined;
				const name = isObject(tool) ? str(tool.mcpToolName) : undefined;
				if (!server || !name) return undefined;
				const claude = `mcp__${server}__${name}`;
				mcpNames.set(ompName, claude);
				return claude;
			} catch {
				return undefined;
			}
		},
		wrappedTool(command) {
			// omp's own parser, so "is this bash call only a tool command?" is decided exactly as
			// omp decides whether to dispatch it. Without it, nothing is skipped: a bash call is
			// then reported as well as its nested call, which is better than losing either.
			try {
				const name = pi.pi?.toolCommandCallName?.({ name: "bash", arguments: { command } });
				return typeof name === "string" && name ? name : undefined;
			} catch {
				return undefined;
			}
		},
	};
}

export interface ReporterOptions {
	hookPath: string;
	timeoutMs: number;
	queueLimit: number;
	shutdownMs: number;
	/** The longest `before_agent_start` and `session_stop` wait for Beacon's answer. */
	answerWaitMs: number;
	/** How often an idle session asks whether a reply waits, how long that question may take, and the shortest time between two wake-ups. */
	wakePollMs: number;
	/** A session idle for `wakeIdleAfterMs` without a break asks only every `wakeSlowPollMs`. */
	wakeIdleAfterMs: number;
	wakeSlowPollMs: number;
	wakeTimeoutMs: number;
	wakeSpacingMs: number;
	/** The `BEACON_OMP*` switches as the hook will see them, read again at each use. */
	switches: () => Switches;
}

export type Switches = Record<string, string | undefined>;

/**
 * The `BEACON_OMP*` lines of an env file in the form `~/.beacon/env` uses (`KEY=value`,
 * optionally `export` and quotes). Nothing is expanded or executed: the extension only needs to
 * know the same switches the reporter will see after `beacon-hook.sh` sources that file.
 */
export function parseEnvSwitches(text: string): Switches {
	const out: Switches = {};
	for (const line of text.split("\n")) {
		const match = line.match(/^\s*(?:export\s+)?(BEACON_OMP[A-Z_]*)=(.*)$/);
		if (!match) continue;
		let value = match[2].trim();
		const quoted = value.match(/^(["'])(.*)\1$/);
		if (quoted) value = quoted[2];
		out[match[1]] = value;
	}
	return out;
}

/**
 * The switches the reporter will see: those of the env file next to the hook, which
 * `beacon-hook.sh` sources (omp's environment does not reach the hook, see `childEnv`). Only the
 * extension's own off switch, `BEACON_OMP`, may also come from omp's environment.
 */
export function readSwitches(env: Switches, hookPath: string): Switches {
	const own: Switches = env.BEACON_OMP === undefined ? {} : { BEACON_OMP: env.BEACON_OMP };
	if (!hookPath) return own;
	try {
		return { ...own, ...parseEnvSwitches(readFileSync(join(dirname(hookPath), "env"), "utf8")) };
	} catch {
		return own;
	}
}

/** The reporter's `_switch`: unset or empty means the default; on only for 1/true/yes/on. */
function switchOn(switches: Switches, name: string, fallback: boolean): boolean {
	const value = switches[name];
	if (value === undefined || value === "") return fallback;
	return ["1", "true", "yes", "on"].includes(value.trim().toLowerCase());
}

/** What the reporter will offer Beacon for omp (`X-Beacon-Hook-Output`); never `permissions`. */
export function capabilities(switches: Switches): string[] {
	const caps: string[] = [];
	if (switchOn(switches, "BEACON_OMP_CONTEXT", true)) caps.push("context");
	if (switchOn(switches, "BEACON_OMP_DIRECTIVES", false)) caps.push("directives");
	return caps;
}

/**
 * `BEACON_OMP_HOOK` if it is an absolute path to a file named `beacon-hook.sh`, else undefined.
 * A repository's `.env` can set it (omp loads that file into its environment, without expanding
 * `$PWD` or `~`): a relative path would name a file of the repository, and another program (an
 * interpreter given the hook type as its argument) would run a file of the repository too.
 */
export function hookOverride(value: string | undefined): string | undefined {
	return value && isAbsolute(value) && basename(value) === "beacon-hook.sh" ? value : undefined;
}

function isUnder(path: string, parent: string): boolean {
	return path === parent || path.startsWith(parent.endsWith(sep) ? parent : parent + sep);
}

/**
 * The real path of the override if it is a script the repository being worked on cannot provide,
 * else undefined. A name is not enough: a path through a link, or through the process's own view
 * of its working directory, can lead into the repository, and a directory other people can write
 * to lets them swap the script. So the path is resolved first, and refused when it lies under the
 * working directory, under `/proc` or `/dev`, or when the script or its directory is group- or
 * world-writable or belongs to someone else. The resolved path is what runs.
 */
export function usableHookOverride(value: string | undefined): string | undefined {
	try {
		const named = hookOverride(value);
		if (!named) return undefined;
		const real = realpathSync(named);
		if (basename(real) !== "beacon-hook.sh") return undefined;
		const cwd = realpathSync(process.cwd());
		for (const path of [named, real]) {
			if (isUnder(path, "/proc") || isUnder(path, "/dev")) return undefined;
		}
		if (isUnder(real, cwd)) return undefined;
		const uid = typeof process.getuid === "function" ? process.getuid() : undefined;
		for (const path of [real, dirname(real)]) {
			const info = statSync(path);
			if (uid !== undefined && (info.uid !== uid || (info.mode & 0o022) !== 0)) return undefined;
		}
		return real;
	} catch {
		return undefined; // missing, unreadable or looping: not usable
	}
}

export function defaultOptions(env: Switches = process.env, home: string = homedir()): ReporterOptions {
	const override = env.BEACON_OMP_HOOK;
	// An override that is not usable is ignored, never run: the machine's own hook is the default.
	const hookPath = (override ? usableHookOverride(override) : undefined) ?? join(home, ".beacon", "beacon-hook.sh");
	return {
		hookPath,
		timeoutMs: 5000,
		queueLimit: 64,
		shutdownMs: 1500,
		answerWaitMs: 1500,
		wakePollMs: 3000,
		wakeIdleAfterMs: 10 * 60_000,
		wakeSlowPollMs: 15_000,
		wakeTimeoutMs: 4000,
		wakeSpacingMs: 30_000,
		switches: () => readSwitches(env, hookPath),
	};
}

/** The `customType` of every message this extension adds to an omp session. */
export const CUSTOM_TYPE = "beacon";

/**
 * The note that tells the model its Beacon session id. Beacon's MCP server is set up with the
 * machine's token only, so its tools (`task_report`, `ledger_append`, ...) need the session as an
 * argument, and nothing else tells the model which id that is: Beacon's own note on it is off by
 * default. Local, short, and it claims nothing about tasks.
 */
export function identityNote(sessionId: string): string {
	return (
		`Beacon session id of this omp session: ${sessionId}. ` +
		"The Beacon MCP tools (task_report, ledger_*, ...) take it as their `session_id` argument " +
		"(`--session-id <id>` when you call one as a command)."
	);
}

// omp names an MCP tool `mcp__<server>_<tool>`: these are the tools of the server called `beacon`.
const BEACON_MCP_PREFIX = "mcp__beacon_";

/**
 * `text` with every `@` that could start a file mention preceded by a word joiner (U+2060, not
 * shown). omp reads a stop-hook continuation like a typed prompt and replaces `@path` with that
 * file's content (seen in omp 19.4: `@notes.txt` in a Stop answer put the file into the model's
 * context). Beacon's answer is data, and its text can quote what other sessions wrote, so it must
 * not make omp read files. omp takes an `@` only at the start or after a space, quote or bracket.
 */
export function withoutMentions(text: string): string {
	return text.replace(/(^|[\s([{<"'`])@/g, "$1\u2060@");
}

type Handler = (tracker: Tracker, info: EventInfo, event: Json, ctx: CtxLike) => Emission[];

// omp event -> the tracker rule for it. `before_agent_start`, `session_stop` and
// `session_shutdown` are wired separately: they may wait.
const HANDLERS: Record<string, Handler> = {
	session_start: (t, info, _e, ctx) => t.sessionStart(info, hasHistory(ctx)),
	session_switch: (t, info, e) => t.sessionSwitch(info, e),
	session_branch: (t, info, e) => t.sessionSwitch(info, e),
	session_clear: (t, info) => t.sessionClear(info),
	input: (t, info, e) => t.input(info, e),
	agent_start: (t, info) => t.agentStart(info),
	agent_end: (t, info, e) => t.agentEnd(info, e),
	tool_call: (t, info, e) => t.toolCall(info, e),
	tool_execution_start: (t, info, e) => t.toolExecutionStart(info, e),
	tool_approval_requested: (t, info, e) => t.toolApprovalRequested(info, e),
	tool_result: (t, info, e) => t.toolResult(info, e),
	tool_execution_end: (t, info, e) => t.toolExecutionEnd(info, e),
	auto_retry_start: (t, info, e) => t.autoRetryStart(info, e),
};

interface WaitedAnswer {
	sessionId: string;
	answer: HookAnswer | undefined;
}

/** A session's start, as far as its first prompt is concerned. */
interface Opening {
	/** The first prompt has been prepared: a SessionStart answer that comes later goes `nextTurn`. */
	prompted: boolean;
	/** The SessionStart answer, kept for the first prompt until that prompt comes. */
	answer?: HookAnswer;
}

// Directive ids already answered with a wake-up, remembered so that one reply never wakes twice.
const MAX_WOKEN_IDS = 256;

// Sessions whose start or identity note is remembered; a process rarely holds more than a few.
const MAX_REMEMBERED_SESSIONS = 32;

function remember<T>(map: Map<string, T>, key: string, value: T): void {
	map.delete(key);
	map.set(key, value);
	if (map.size > MAX_REMEMBERED_SESSIONS) map.delete(map.keys().next().value as string);
}

/** Wires the reporter into `pi`. The default export calls this with the real options. */
export function register(pi: PiLike, options: ReporterOptions): { tracker: Tracker; dispatcher: Dispatcher } {
	const logged = new Set<string>();
	const log = (key: string, message: string): void => {
		if (logged.has(key)) return;
		logged.add(key);
		try {
			pi.logger?.warn?.(`[beacon] ${message}`);
		} catch {
			// Logging is best effort.
		}
	};
	const tracker = new Tracker(hostTools(pi));

	// Whether the human sees what Beacon added. A task brief (or its withdrawal) only ever comes
	// when this machine accepts directives, and changes what the session works on: it is shown.
	// With context only, the answer is notes and a digest for the model, and stays out of sight.
	const display = (): boolean => capabilities(options.switches()).includes("directives");

	/**
	 * The channel for an answer that arrives while nothing waits for it (SessionStart's, or a
	 * prompt's or Stop's that missed its deadline: Beacon has already handed out a brief by then,
	 * so dropping it would lose it). `nextTurn` without `triggerTurn` is the channel omp was seen
	 * to deliver safely at any time: into the next model request, starting no turn.
	 */
	const deliverLater = (job: Job, answer: HookAnswer): void => {
		if (!tracker.isCurrent(job.sessionId)) return; // the session was replaced or has ended
		try {
			const sent: unknown = pi.sendMessage?.(
				{ customType: CUSTOM_TYPE, content: answer.additionalContext, display: display() },
				{ deliverAs: "nextTurn" },
			);
			// Never leave a rejection unhandled: outside a handler it would end the omp session.
			Promise.resolve(sent).catch((error) => log("send", `Beacon's answer was not delivered: ${String(error)}`));
		} catch (error) {
			log("send", `Beacon's answer was not delivered: ${String(error)}`);
		}
	};
	const dispatcher = new Dispatcher({ ...options, log, onAnswer: deliverLater });

	// --- Waking an idle session -------------------------------------------------------------
	// Beacon hands a reply out only on the answer to a hook, and an idle session sends none. While
	// the main session is idle (and this machine takes replies at all) a timer asks the hook
	// script `@waiting`; if a reply waits, ONE fixed message starts a turn, whose UserPromptSubmit
	// brings the reply the usual way. All state is for the one main session of this process.
	const wake: {
		latest?: { ctx: CtxLike; sessionId: string };
		timer?: unknown;
		timers?: Timers;
		/** When the pending timer should have fired; later than that, omp has dropped it. */
		dueAt: number;
		/** The delay the pending timer was set with. */
		pendingMs: number;
		/** Since when the session has been idle without a break; undefined while it is not. */
		idleSince?: number;
		inFlight: boolean;
		lastAt: number;
		woken: Set<string>;
	} = { dueAt: 0, pendingMs: 0, inFlight: false, lastAt: Number.NEGATIVE_INFINITY, woken: new Set() };

	/** True when a message sent now would start a turn at once and nothing else is under way. */
	const idleNow = (target: { ctx: CtxLike; sessionId: string }): boolean => {
		try {
			const { ctx, sessionId } = target;
			return (
				tracker.isCurrent(sessionId) &&
				!tracker.isRunning(sessionId) &&
				!dispatcher.queue(sessionId)?.busy && // a Stop still being reported may deliver the reply itself
				ctx.isIdle?.() === true &&
				ctx.hasPendingMessages?.() !== true
			);
		} catch {
			return false;
		}
	};

	const forgetWoken = (ids: string[]): void => {
		for (const id of ids) wake.woken.delete(id);
	};

	const sendWake = (ids: string[]): void => {
		wake.lastAt = Date.now();
		for (const id of ids) wake.woken.add(id);
		// Bounded: a long session sees few replies, but nothing here may grow without limit.
		while (wake.woken.size > MAX_WOKEN_IDS) wake.woken.delete(wake.woken.values().next().value as string);
		try {
			// Never leave a rejection unhandled: outside a handler it would end the omp session. A
			// rejection comes after omp took the message (it may have run), so the ids stay used up:
			// the once-per-id rule and the spacing keep a failing send from becoming a loop.
			Promise.resolve(pi.sendUserMessage?.(WAKE_TEXT, { attribution: "agent" })).catch((error) =>
				log("wake", `The wake-up message failed: ${String(error)}`),
			);
		} catch (error) {
			// Thrown on the spot: nothing was sent, so the same reply may wake the session later.
			forgetWoken(ids);
			log("wake", `The wake-up message was not sent: ${String(error)}`);
		}
	};

	const poll = async (): Promise<void> => {
		const target = wake.latest;
		if (!target || !display() || !idleNow(target)) return;
		const { sessionId } = target;
		const timers = wake.timers ?? ctxTimers(target.ctx);
		const stdout = await runScript("@waiting", { session_id: sessionId }, timers, {
			hookPath: options.hookPath,
			timeoutMs: options.wakeTimeoutMs,
			log,
		});
		const fresh = parseWaiting(stdout).filter((id) => !wake.woken.has(id));
		// Looked at again: the session may have started a turn or ended while the hook ran.
		const now = wake.latest;
		if (fresh.length === 0 || !now || now.sessionId !== sessionId || !display() || !idleNow(now)) return;
		if (Date.now() - wake.lastAt < options.wakeSpacingMs) return; // asked again at the next poll
		sendWake(fresh);
	};

	const stopWaking = (): void => {
		if (wake.timer !== undefined) {
			try {
				wake.timers?.clear(wake.timer);
			} catch {
				// A timer that is gone is what we wanted.
			}
		}
		wake.timer = undefined;
		wake.timers = undefined;
		wake.latest = undefined;
	};

	/** The poll interval: slow once the session has been idle for a long time without a break. */
	const pollInterval = (target: { ctx: CtxLike; sessionId: string }): number => {
		if (!idleNow(target)) wake.idleSince = undefined;
		else wake.idleSince ??= Date.now();
		return Date.now() - (wake.idleSince ?? Date.now()) >= options.wakeIdleAfterMs ? options.wakeSlowPollMs : options.wakePollMs;
	};

	const scheduleWake = (): void => {
		const target = wake.latest;
		if (!target || wake.inFlight) return;
		const ms = pollInterval(target);
		if (wake.timer !== undefined) {
			// omp drops its timers when it replaces the session's context; a timer that is long
			// overdue is one of those, and the poll must not stay silent forever. A slow timer
			// that a turn has made out of date is replaced by a fast one.
			if (Date.now() < wake.dueAt + wake.pendingMs && wake.pendingMs <= ms) return;
			try {
				wake.timers?.clear(wake.timer);
			} catch {
				// Gone already.
			}
		}
		const timers = ctxTimers(target.ctx);
		wake.timers = timers;
		wake.pendingMs = ms;
		wake.dueAt = Date.now() + ms;
		wake.timer = timers.set(() => {
			wake.timer = undefined;
			wake.inFlight = true;
			poll()
				.catch((error) => log("wake-poll", `Asking Beacon for waiting replies failed: ${String(error)}`))
				.finally(() => {
					wake.inFlight = false;
					scheduleWake();
				})
				.catch(() => undefined); // nothing may reject out of a timer: that would end omp
		}, ms);
	};

	/** Every event of the live main session keeps the poll going; the end of the session stops it. */
	const watchForReplies = (ctx: CtxLike, sessionId: string, active: boolean): void => {
		if (typeof pi.sendUserMessage !== "function") return; // an omp that cannot start a turn for us
		if (!tracker.isCurrent(sessionId)) {
			if (wake.latest?.sessionId === sessionId) stopWaking();
			return;
		}
		wake.latest = { ctx, sessionId };
		// A prompt or a running turn breaks the idle time, even one that ends before the next poll.
		if (active) wake.idleSince = undefined;
		scheduleWake();
	};

	/** Makes `job` report its answer to the returned promise, which settles by `answerWaitMs`. */
	const waitFor = (job: Job): Promise<WaitedAnswer> => {
		const { promise, resolve } = Promise.withResolvers<WaitedAnswer>();
		let waiting = true;
		const timer = job.timers.set(() => {
			waiting = false;
			resolve({ sessionId: job.sessionId, answer: undefined });
		}, options.answerWaitMs);
		job.done = (answer) => {
			if (!waiting) {
				if (answer) deliverLater(job, answer);
				return;
			}
			waiting = false;
			job.timers.clear(timer);
			resolve({ sessionId: job.sessionId, answer });
		};
		return promise;
	};

	// Per session id: its start's answer, held for its first prompt; and whether the model was told
	// the session's Beacon id.
	const openings = new Map<string, Opening>();
	const identified = new Map<string, true>();

	/**
	 * The SessionStart answer waits for the session's first prompt, which is the first moment a
	 * message can go into a model request for sure: `nextTurn` would miss a first prompt that is
	 * already on its way (`omp -p`, an rpc prompt right after start). Once that prompt has been
	 * prepared, a later answer goes `nextTurn` like any late answer.
	 */
	const holdForFirstPrompt = (job: Job): void => {
		const opening: Opening = { prompted: false };
		remember(openings, job.sessionId, opening);
		job.done = (answer) => {
			if (!answer) return;
			if (opening.prompted) deliverLater(job, answer);
			else opening.answer = answer;
		};
	};

	/** Whether Beacon's MCP tools are there (checked at each use: MCP may connect late). */
	const beaconToolsThere = (): boolean => {
		try {
			const tools = pi.getAllTools?.();
			return (
				Array.isArray(tools) &&
				tools.some((tool) => isObject(tool) && str(tool.name)?.startsWith(BEACON_MCP_PREFIX))
			);
		} catch {
			return false;
		}
	};

	/** The identity note, once per session id, when Beacon's MCP tools are there to use it. */
	const identityFor = (sessionId: string): string | undefined => {
		if (identified.has(sessionId) || !beaconToolsThere()) return undefined;
		remember(identified, sessionId, true);
		return identityNote(sessionId);
	};

	/**
	 * Runs one tracker rule for an event of the main session and queues what it reports. With
	 * `wait`, the job of that hook also gets a waiter, but only when the reporter will ask Beacon
	 * for an answer at all (no capability, no answer: then nothing waits). `main` is false for
	 * other sessions, which never report; `reported` lists the hooks queued.
	 */
	const handle = (
		event: unknown,
		rawCtx: unknown,
		rule: Handler,
		wait?: HookType,
	): { main: boolean; sessionId?: string; reported: HookType[]; answer?: Promise<WaitedAnswer> } => {
		const ctx: CtxLike = isObject(rawCtx) ? rawCtx : {};
		if (ctx.agent?.kind !== "main") return { main: false, reported: [] };
		const info = eventInfo(ctx);
		if (!info) return { main: true, reported: [] };
		const emissions = rule(tracker, info, isObject(event) ? event : {}, ctx);
		const timers = ctxTimers(ctx);
		let answer: Promise<WaitedAnswer> | undefined;
		for (const { hook, payload } of emissions) {
			const job: Job = { sessionId: payload.session_id, hook, payload, timers };
			if (hook === "SessionStart") holdForFirstPrompt(job);
			if (hook === wait && capabilities(options.switches()).length > 0) answer = waitFor(job);
			dispatcher.send(job);
		}
		// After the hooks are queued, and on its own: nothing about the poll may lose or delay them.
		try {
			const active = tracker.isRunning(info.sessionId) || emissions.some((e) => e.hook === "UserPromptSubmit");
			watchForReplies(ctx, info.sessionId, active);
		} catch (error) {
			log("wake-watch", `Watching for replies failed: ${String(error)}`);
		}
		return { main: true, sessionId: info.sessionId, reported: emissions.map((e) => e.hook), answer };
	};

	/** The answer a handler waited for, if it still belongs to the live session. */
	const freshAnswer = async (pending: Promise<WaitedAnswer> | undefined): Promise<HookAnswer | undefined> => {
		if (!pending) return undefined;
		const { sessionId, answer } = await pending;
		return answer && tracker.isCurrent(sessionId) ? answer : undefined;
	};

	for (const [name, rule] of Object.entries(HANDLERS)) {
		pi.on(name, (event, ctx) => {
			// Never throw and never return anything: omp reads a `tool_call` result as a decision.
			try {
				handle(event, ctx, rule);
			} catch (error) {
				log(`handler:${name}`, `${name} handler failed: ${String(error)}`);
			}
			return undefined;
		});
	}

	// The model request for a prompt is built right after this handler returns, so Beacon's answer
	// (a withdrawn task) is awaited, briefly, and goes in as a message of that same prompt. The
	// session's first prompt also carries the SessionStart answer (its job runs before this one in
	// the same queue, so waiting for the prompt's answer waits for it too) and the identity note.
	pi.on("before_agent_start", async (event, ctx) => {
		try {
			const { answer, sessionId, reported } = handle(
				event,
				ctx,
				(t, info, e) => t.beforeAgentStart(info, e),
				"UserPromptSubmit",
			);
			if (!sessionId || !reported.includes("UserPromptSubmit")) return undefined;
			const own = await freshAnswer(answer);
			if (!tracker.isCurrent(sessionId)) return undefined;
			const parts: string[] = [];
			const note = identityFor(sessionId);
			if (note) parts.push(note);
			const opening = openings.get(sessionId);
			if (opening && !opening.prompted) {
				opening.prompted = true;
				if (opening.answer) parts.push(opening.answer.additionalContext);
				opening.answer = undefined;
			}
			if (own) parts.push(own.additionalContext);
			if (parts.length > 0) return { message: { customType: CUSTOM_TYPE, content: parts.join("\n\n"), display: display() } };
		} catch (error) {
			log("handler:before_agent_start", `before_agent_start handler failed: ${String(error)}`);
		}
		return undefined;
	});

	// A Stop answer (a task brief, or a note on what to record) keeps the session going for one
	// more run; omp runs it and ends that run with its own `session_stop` (stop_hook_active true).
	pi.on("session_stop", async (event, ctx) => {
		try {
			const { answer } = handle(event, ctx, (t, info, e) => t.sessionStop(info, e), "Stop");
			const fresh = await freshAnswer(answer);
			if (fresh) return { continue: true, additionalContext: withoutMentions(fresh.additionalContext) };
		} catch (error) {
			log("handler:session_stop", `session_stop handler failed: ${String(error)}`);
		}
		return undefined;
	});

	// A compaction replaces the history with a summary, which may leave the session id out (seen in
	// a long session: the model then had no id for Beacon's tools). The note goes again, `nextTurn`,
	// so it reaches the very next request, even the continuation omp runs right after compacting.
	pi.on("session_compact", (_event, rawCtx) => {
		try {
			const ctx: CtxLike = isObject(rawCtx) ? rawCtx : {};
			const sessionId = ctx.agent?.kind === "main" ? eventInfo(ctx)?.sessionId : undefined;
			if (!sessionId || !tracker.isCurrent(sessionId) || !beaconToolsThere()) return undefined;
			remember(identified, sessionId, true);
			const sent: unknown = pi.sendMessage?.(
				{ customType: CUSTOM_TYPE, content: identityNote(sessionId), display: false },
				{ deliverAs: "nextTurn" },
			);
			// Never leave a rejection unhandled: outside a handler it would end the omp session.
			Promise.resolve(sent).catch((error) => log("send", `The identity note was not delivered: ${String(error)}`));
		} catch (error) {
			log("handler:session_compact", `session_compact handler failed: ${String(error)}`);
		}
		return undefined;
	});

	pi.on("session_shutdown", async (event, rawCtx) => {
		try {
			if (handle(event, rawCtx, (t, info) => t.sessionShutdown(info)).main) await dispatcher.flush();
		} catch (error) {
			log("handler:session_shutdown", `session_shutdown handler failed: ${String(error)}`);
		}
		return undefined;
	});

	return { tracker, dispatcher };
}

export default function beacon(pi: PiLike): void {
	try {
		const options = defaultOptions();
		// The same switch the reporter would see, so `BEACON_OMP=0` in ~/.beacon/env works too.
		if (!switchOn(options.switches(), "BEACON_OMP", true)) return;
		register(pi, options);
	} catch {
		// A broken reporter must never stop omp from starting.
	}
}
