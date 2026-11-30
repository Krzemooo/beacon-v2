# beacon-agent

The machine agent: it runs on a machine you connected to Beacon, opens one outbound WebSocket to
Beacon and, when Beacon asks, lists, starts, feeds and stops Claude Code sessions on this machine.
It never listens on a port. How it fits into Beacon, the protocol and the safety model:
[`docs/agent.md`](../docs/agent.md).

Nothing happens until three things are true: Beacon runs with `BEACON_AGENT_ENABLED=true`, the
machine's agent switch is on in Beacon, and `allowed_roots` below names the directories sessions may
start in. `allowed_tools` decides which tool rules a session may be given.

## Requirements

- Python 3.11 or newer (`tomllib`, `asyncio.TaskGroup`); one dependency, `websockets`.
- The Beacon reporter installed on this machine (the agent uses its token, `~/.beacon/token`).
- Claude Code, with `--session-id` (older versions get no headless sessions; `beacon-agent check`
  and the log say why).
- For interactive sessions: tmux 3 or newer (macOS and Linux only).

## Install

From a checkout of this repository, with [uv](https://docs.astral.sh/uv/) (or pipx):

```bash
uv tool install ./agent          # puts beacon-agent on your PATH
```

Then write `~/.beacon/agent/config.toml`:

```toml
beacon_url = "https://beacon.example"           # https://; see allow_insecure_http
token_file = "/home/<user>/.beacon/token"       # the reporter's machine token
allowed_roots = ["/home/<user>/src"]            # empty: every start is refused
allowed_tools = ["Read", "Edit", "Bash(npm test *)"]  # empty: any tool rule is refused
max_concurrent = 2
claude_path = "/home/<user>/.local/bin/claude"  # absolute: services get a tiny PATH
tmux_path = "/usr/bin/tmux"                     # optional; without it, no interactive sessions
tmux_socket = ""                                # optional `tmux -L` server name
ca_file = ""                                    # optional private CA bundle
tls_allow_legacy_ca = false
interactive_ready_s = 15                        # how long claude gets to draw its screen
allow_insecure_http = false
```

`beacon_url` must be `https://`. Plain `http://` is accepted for a loopback address (Beacon on this
machine) or with `allow_insecure_http = true`, which you set only for a network you trust: the
connection carries the machine token and the commands that start sessions. `BEACON_CA_FILE` and
`BEACON_TLS_ALLOW_LEGACY_CA=1` in the environment override the two TLS settings, as for the
reporter.

`allowed_tools` lists the permission rules a session may be started with (`--allowedTools`). A rule
Beacon sends must match an entry exactly, or the start is refused and claude never runs; with none
listed, only starts without tool rules are accepted. Keep shell rules narrow (`Bash(npm test *)`):
a bare `Bash` lets a session run any command without asking.

`beacon-agent check` reads the file and prints what the agent would do (the token itself is never
printed).

## Run

`beacon-agent run` connects and serves until stopped (SIGINT or SIGTERM); `--verbose` logs more
(never the token). Run it under your service manager as your own user, so sessions start with your
environment and your Claude Code login. A systemd user unit, for example:

```ini
# ~/.config/systemd/user/beacon-agent.service
[Unit]
Description=Beacon machine agent

[Service]
ExecStart=/home/<user>/.local/bin/beacon-agent run
Restart=on-failure

[Install]
WantedBy=default.target
```

When another agent of the same machine takes the connection over, this one logs it and tries again
after 1 to 2 minutes, doubling up to 30: run one agent per machine. A refusal (unknown token, agent switched off) is retried every 5 minutes; `beacon-agent
reconnect` makes a waiting agent try at once, and `beacon-agent status` shows what it is doing.

Headless runs are started in their own process group and write to files, so they keep going when the
agent restarts; the next agent reports the ones that ended meanwhile.

## Files

All in `~/.beacon/agent/` (`BEACON_AGENT_HOME` moves it), readable by you only:

| File | What |
|---|---|
| `config.toml` | the settings above |
| `actions.jsonl` | every action received (before it runs), every refusal and result; rotated at 10 MB |
| `results.json` | the results of the last 1,000 action ids, so a repeated id is answered, not rerun |
| `state.json` | the sessions this agent started |
| `status.json` | what `beacon-agent status` prints |
| `runs/<session id>.jsonl` | a headless run's output (stream-json); `.err` its stderr |

## Develop

```bash
cd agent
uv sync --python 3.11
uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest
```

The tests use a fake Beacon (a WebSocket server on loopback) and a fake `claude`
(`tests/fake_claude.py`), never the real one; the tmux tests run a private tmux server per test.
`protocol/examples/` and `protocol/invalid/` are the shared protocol fixtures: Beacon's suite loads
them too. CI runs this suite on Linux, macOS and Windows.
