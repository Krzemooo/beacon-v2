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
    emit({"type": "system", "subtype": "init", "session_id": session})

    def on_term(signum, frame):  # noqa: ANN001
        emit({"type": "result", "is_error": True, "result": "terminated", "session_id": session})
        sys.exit(143)

    signal.signal(signal.SIGTERM, on_term)
    if os.environ.get("FAKE_CLAUDE_IGNORE_INT") == "1":
        signal.signal(signal.SIGINT, signal.SIG_IGN)
    if sys.platform == "win32" and hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, lambda s, f: sys.exit(130))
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


def interactive(argv: list) -> int:
    record({"argv": argv, "cwd": os.getcwd(), "interactive": True})
    print("fake claude ready >", flush=True)
    for line in sys.stdin:
        text = line.rstrip("\n")
        # Bracketed paste markers, if the terminal added them, and a lone
        # Escape (a real claude closes a dialog or clears with it).
        text = text.replace("\x1b[200~", "").replace("\x1b[201~", "").replace("\x1b", "")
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
