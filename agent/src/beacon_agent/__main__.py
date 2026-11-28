"""``beacon-agent``: the command line.

beacon-agent check        read the config and say what the agent would do
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from beacon_agent import __version__
from beacon_agent.config import Config, ConfigError, load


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
    lines.append(f"claude:          {config.claude_path or 'not configured'}")
    lines.append(
        f"tmux:            {config.tmux_path or 'not configured (no interactive sessions)'}"
    )
    if config.ca_file:
        lines.append(f"CA file:         {config.ca_file}")
    if config.tls_allow_legacy_ca:
        lines.append("TLS:             private CAs without keyUsage accepted")
    for key in sorted(config.extra):
        lines.append(f"Unknown setting: {key} (ignored)")
    return lines


def cmd_check(args: argparse.Namespace) -> int:
    try:
        config = load(Path(args.config) if args.config else None)
        config.read_token()
    except ConfigError as exc:
        print(f"beacon-agent: {exc}", file=sys.stderr)
        return 1
    print("\n".join(describe(config)))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="beacon-agent", description=__doc__.splitlines()[0])
    parser.add_argument("--version", action="version", version=f"beacon-agent {__version__}")
    parser.add_argument("--config", help="config file (default: ~/.beacon/agent/config.toml)")
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check", help="read the config and say what the agent would do")
    check.set_defaults(func=cmd_check)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    code: int = args.func(args)
    return code


if __name__ == "__main__":
    sys.exit(main())
