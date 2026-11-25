# Beacon reporter

A standalone Python script (standard library only, Python 3.9+) that Claude Code runs on every
hook. It turns the hook into a Beacon event and sends it to `POST /events`.

It never breaks the session it reports on. On the `report` path every error is swallowed, the exit
code is always 0, and Beacon gets at most `BEACON_TIMEOUT` seconds (default 2).

## Install on a machine

In the panel, open **Machines → Add machine** and run the command it shows on the new machine:

```bash
curl -fsSL https://beacon.example/install.sh | sh -s -- be_xxxxxxxx
```

The token is single use and expires after 30 minutes. The command:

1. downloads `beacon_reporter.py` and `beacon-hook.sh` from Beacon,
2. copies them into `~/.beacon` (mode 0700),
3. trades the token for this machine's own token (`~/.beacon/token`, mode 0600),
4. writes `~/.beacon/env` (URL, machine name),
5. adds one entry per hook type to `~/.claude/settings.json`, keeping a backup and leaving every
   other entry alone,
6. checks that Beacon accepts the new credential.

Options go after the token: `--machine NAME` reports under a name other than the hostname. If
Beacon uses a private CA and the machine's Python is 3.13 or newer, put
`BEACON_TLS_ALLOW_LEGACY_CA=1` before `sh`. Python 3.13 rejects CA certificates without a
`keyUsage` extension, and the installer remembers the setting in `~/.beacon/env`.

Running the command again with a new token re-installs. The machine's old credential is revoked,
and the hook entries are replaced, not duplicated.

## Remove

```bash
python3 ~/.beacon/beacon_reporter.py uninstall   # removes exactly the entries it added
rm -rf ~/.beacon                                  # and the credential
```

Revoke the machine in the panel as well.

## Settings (`~/.beacon/env`)

| Variable | Meaning |
|---|---|
| `BEACON_URL` | Beacon's address |
| `BEACON_MACHINE` | the name events carry; must match the enrolled name |
| `BEACON_TOKEN_FILE` | this machine's token |
| `BEACON_INGEST_SECRET` | alternative to a token: the server's shared secret (Beacon v1 setups) |
| `BEACON_TIMEOUT` | seconds to wait for Beacon, default 2 |
| `BEACON_TRANSCRIPT=1` | also send the last few conversation turns on Stop, Notification, PermissionRequest and failures |
| `BEACON_GIT=0` | do not send the repository's git remote, branch and HEAD (sent by default so Beacon can group sessions by project; any user or token in the remote URL is stripped first) |
| `BEACON_TLS_ALLOW_LEGACY_CA=1` | accept a private CA without `keyUsage` |

## Git context and the cache

Every event carries the working directory's `origin` remote, and `SessionStart`,
`UserPromptSubmit` and `Stop` also carry the branch and short HEAD. The reporter runs on every
tool call, so each `git` call is capped at 300 ms and the answers are cached per directory in
`~/.beacon/cache.json` (remote 10 minutes, branch and HEAD 30 seconds, "not a repository" too).
Deleting the file is always safe.

## Machines set up for Beacon v1

The event format and the HMAC tokens from the shared `BEACON_INGEST_SECRET` are unchanged. A v1
machine reports to this Beacon once its `BEACON_URL` points here and the server has the same
secret. Such machines are not listed under Machines, because they never enrolled.
