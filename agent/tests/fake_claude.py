"""A stand-in for the ``claude`` CLI, for tests only. Never a real session.

    claude --version | --help
    claude -p (--session-id U | --resume U) ...   prompt on stdin
    claude --session-id U ...                     "interactive": reads lines

Headless prompts steer it: ``SLEEP n`` runs for n seconds, ``FAIL`` ends
with an error result. Every invocation is appended to $FAKE_CLAUDE_LOG as
one JSON line (argv, cwd, the prompt or the lines typed in).
FAKE_CLAUDE_IGNORE_INT=1 makes it ignore SIGINT (so a stop must escalate);
FAKE_CLAUDE_OLD=1 makes --help look like a claude without --session-id.
"""

import json
import os
import signal
import sys
import time


def record(entry: dict) -> None:
    path = os.environ.get("FAKE_CLAUDE_LOG")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry) + "\n")


def emit(item: dict) -> None:
    sys.stdout.write(json.dumps(item) + "\n")
    sys.stdout.flush()


def option(argv: list, name: str):
    return argv[argv.index(name) + 1] if name in argv else None


def headless(argv: list) -> int:
    session = option(argv, "--session-id") or option(argv, "--resume")
    prompt = sys.stdin.read()
    record({"argv": argv, "cwd": os.getcwd(), "prompt": prompt})

    def on_term(signum, frame):  # noqa: ANN001
        emit({"type": "result", "is_error": True, "result": "terminated", "session_id": session})
        sys.exit(143)

    # Handlers first: once "init" is written, a test may signal the run.
    signal.signal(signal.SIGTERM, on_term)
    if os.environ.get("FAKE_CLAUDE_IGNORE_INT") == "1":
        signal.signal(signal.SIGINT, signal.SIG_IGN)
    if sys.platform == "win32" and hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, lambda s, f: sys.exit(130))
    emit({"type": "system", "subtype": "init", "session_id": session})

    try:
        if prompt.startswith("SLEEP "):
            deadline = time.monotonic() + float(prompt.split()[1])
            while time.monotonic() < deadline:
                time.sleep(0.05)
    except KeyboardInterrupt:
        emit({"type": "result", "is_error": True, "result": "interrupted", "session_id": session})
        return 130
    failed = prompt.startswith("FAIL")
    emit(
        {
            "type": "result",
            "subtype": "error" if failed else "success",
            "is_error": failed,
            "result": ("failed: " if failed else "echo: ") + prompt.strip(),
            "session_id": session,
            "total_cost_usd": 0.01,
        }
    )
    return 1 if failed else 0


DIALOG = "Do you want to proceed?\n\u276f 1. Yes\n  2. No"


def interactive(argv: list) -> int:
    record({"argv": argv, "cwd": os.getcwd(), "interactive": True})
    # A dialog like Claude Code's: FAKE_CLAUDE_DIALOG=1 opens one at start,
    # typing ASK opens one later. Its next line answers it; one starting
    # with Escape declines it.
    dialog = os.environ.get("FAKE_CLAUDE_DIALOG") == "1"
    print(DIALOG if dialog else "fake claude ready >", flush=True)
    for line in sys.stdin:
        text = line.rstrip("\n").replace("\x1b[200~", "").replace("\x1b[201~", "")
        if dialog:
            dialog = False
            # Clear the screen as a full-screen program redraws it.
            print("\x1b[2J\x1b[Hfake claude ready >", flush=True)
            if not text.startswith("\x1b"):
                record({"answered": text})
                continue
            record({"declined": True})
        text = text.replace("\x1b", "")
        if text == "ASK":
            record({"typed": text})
            dialog = True
            print(DIALOG, flush=True)
            continue
        record({"typed": text})
        print(f"got: {text}", flush=True)
        if text.strip() == "/exit":
            return 0
    return 0


def main() -> int:
    argv = sys.argv[1:]
    if "--version" in argv:
        print("2.1.330 (Claude Code)")
        return 0
    if "--help" in argv:
        flags = ["-p, --print", "--output-format", "--permission-mode", "--resume"]
        if os.environ.get("FAKE_CLAUDE_OLD") != "1":
            flags += ["--session-id <uuid>", "--permission-prompts <mode>"]
        print("Usage: claude [options]\n" + "\n".join(flags))
        return 0
    if "-p" in argv:
        return headless(argv)
    return interactive(argv)


if __name__ == "__main__":
    sys.exit(main())
