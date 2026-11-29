"""``beacon-agent``: the command line.

beacon-agent run          connect to Beacon and serve (what the service runs)
beacon-agent check        read the config and say what the agent would do
beacon-agent status       is the running agent connected, what does it run
beacon-agent reconnect    make the running agent reconnect now
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import signal
import sys
from pathlib import Path

from beacon_agent import __version__
from beacon_agent.actionlog import ActionLog
from beacon_agent.config import Config, ConfigError, load
from beacon_agent.connection import Agent, Outcome
from beacon_agent.executor import build_executor


def describe(config: Config) -> list[str]:
    """What ``check`` prints about the configuration, one line each."""
    lines = [
        f"Beacon:          {config.beacon_url} ({config.ws_url})",
        f"Machine token:   {config.token_file}",
        f"Agent directory: {config.home}",
    ]
    if config.allowed_roots:
        for root in config.allowed_roots:
            note = "" if root.is_dir() else "  (missing)"
            lines.append(f"Allowed root:    {root}{note}")
    else:
        lines.append("Allowed roots:   none, so every start_session is refused")
    lines.append(f"Max concurrent:  {config.max_concurrent}")
    if config.allowed_tools:
        lines.append(f"Allowed tools:   {', '.join(config.allowed_tools)}")
    else:
        lines.append("Allowed tools:   none, so every start that asks for a tool rule is refused")
    lines.append(f"claude:          {config.claude_path or 'not configured'}")
    lines.append(
        f"tmux:            {config.tmux_path or 'not configured (no interactive sessions)'}"
    )
    if config.ca_file:
        lines.append(f"CA file:         {config.ca_file}")
    if config.tls_allow_legacy_ca:
        lines.append("TLS:             private CAs without keyUsage accepted")
    if config.ws_url.startswith("ws://"):
        lines.append("Warning:         plain http://, the token and commands are not encrypted")
    for key in sorted(config.extra):
        lines.append(f"Unknown setting: {key} (ignored)")
    return lines


def cmd_check(args: argparse.Namespace) -> int:
    try:
        config = _config(args)
        config.read_token()
    except ConfigError as exc:
        print(f"beacon-agent: {exc}", file=sys.stderr)
        return 1
    print("\n".join(describe(config)))
    return 0


def _config(args: argparse.Namespace) -> Config:
    return load(Path(args.config) if args.config else None)


async def _run(config: Config, token: str) -> Outcome:
    agent = Agent(
        config,
        build_executor(config),
        ActionLog(config.log_file, config.results_file),
        token=token,
    )
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        # Windows has no add_signal_handler; Ctrl+C still raises
        # KeyboardInterrupt there, and the Scheduled Task ends the process.
        with contextlib.suppress(NotImplementedError, RuntimeError):
            loop.add_signal_handler(signum, agent.stop)
    return await agent.run_forever()


def cmd_run(args: argparse.Namespace) -> int:
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    # websockets logs every request header at DEBUG, the Authorization
    # header (the machine token) included: never let --verbose print it.
    logging.getLogger("websockets").setLevel(logging.INFO)
    try:
        config = _config(args)
        token = config.read_token()
    except ConfigError as exc:
        logging.error("%s", exc)
        return 1
    try:
        outcome = asyncio.run(_run(config, token))
    except KeyboardInterrupt:
        return 0
    # Only an explicit stop (SIGINT, SIGTERM) gets here: a takeover by
    # another agent is waited out and retried inside run_forever.
    logging.info("beacon-agent stopped (%s)", outcome.value)
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    try:
        config = _config(args)
    except ConfigError as exc:
        print(f"beacon-agent: {exc}", file=sys.stderr)
        return 1
    try:
        status = json.loads((config.home / "status.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        print("No status yet: the agent has not run (or not since it was installed).")
        return 1
    print(f"State:    {status.get('state')} since {status.get('since')}")
    if status.get("detail"):
        print(f"Detail:   {status['detail']}")
    if status.get("next_attempt_in") is not None:
        print(f"Retrying: in {status['next_attempt_in']} s")
    print(f"Running sessions: {status.get('running_sessions', 0)}")
    return 0


def cmd_reconnect(args: argparse.Namespace) -> int:
    try:
        config = _config(args)
    except ConfigError as exc:
        print(f"beacon-agent: {exc}", file=sys.stderr)
        return 1
    config.home.mkdir(parents=True, exist_ok=True)
    (config.home / "reconnect").touch()
    print("Asked the running agent to reconnect now (it checks once a second while waiting).")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="beacon-agent", description=__doc__.splitlines()[0])
    parser.add_argument("--version", action="version", version=f"beacon-agent {__version__}")
    parser.add_argument("--config", help="config file (default: ~/.beacon/agent/config.toml)")
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check", help="read the config and say what the agent would do")
    check.set_defaults(func=cmd_check)
    run = sub.add_parser("run", help="connect to Beacon and serve (the service runs this)")
    run.add_argument("--verbose", action="store_true")
    run.set_defaults(func=cmd_run)
    status = sub.add_parser("status", help="what the running agent is doing")
    status.set_defaults(func=cmd_status)
    reconnect = sub.add_parser("reconnect", help="make the running agent reconnect now")
    reconnect.set_defaults(func=cmd_reconnect)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    code: int = args.func(args)
    return code


if __name__ == "__main__":
    sys.exit(main())
