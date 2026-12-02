"""Credential-shaped text in hook events is redacted before it is stored.

A hook event is telemetry: it is never refused for what its text says. Each
test posts a real event and reads both places the text lands: the session's
``last_message`` and the event row.
"""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from beacon import secret_scan
from beacon.config import Settings
from beacon.ingest.redaction import redact_text
from beacon.secret_scan import WITHHELD
from tests.board_helpers import fetch
from tests.conftest import auth_for, live_stream, make_event

# Synthetic values built from repeated characters: nothing here is a real credential.
GITHUB_TOKEN = "ghp_" + "a1" * 20
BEARER = "Bearer " + "b2" * 15
CLOUD_KEY = "AKIA" + "Z" * 16
API_KEY = "sk-" + "x" * 30
PEM_HEADER = "-----BEGIN OPENSSH PRIVATE KEY-----"


def _post(client: TestClient, **overrides: Any) -> dict[str, Any]:
    event = make_event(**overrides)
    response = client.post("/events", json=event, headers=auth_for(event))
    assert response.status_code == 204, response.text
    assert response.content == b""
    return event


def _stored(settings: Settings, event: dict[str, Any]) -> tuple[str | None, str | None]:
    """(``sessions.last_message``, ``events.message``) for ``event``."""
    [session] = fetch(
        settings, "SELECT last_message FROM sessions WHERE session_id = :id", id=event["session_id"]
    )
    [stored] = fetch(
        settings, "SELECT message FROM events WHERE event_id = :id", id=event["event_id"]
    )
    return session.last_message, stored.message


@pytest.mark.parametrize(
    ("hook", "message", "expected"),
    [
        (
            "PreToolUse",
            f"Bash: gh auth login --with-token {GITHUB_TOKEN}",
            f"Bash: gh auth login --with-token {WITHHELD}",
        ),
        (
            "PreToolUse",
            f'Bash: curl -H "Authorization: {BEARER}" https://api.example.com/v1',
            f'Bash: curl -H "Authorization: {WITHHELD}" https://api.example.com/v1',
        ),
        (
            "PreToolUse",
            f"Bash: AWS_ACCESS_KEY_ID={CLOUD_KEY} aws s3 ls",
            f"Bash: AWS_ACCESS_KEY_ID={WITHHELD} aws s3 ls",
        ),
        (
            "PreToolUse",
            "Bash: mysql -u app --password=hunter2hunter2 shop",
            f"Bash: mysql -u app --{WITHHELD} shop",
        ),
        (
            "PostToolUse",
            f"Bash: export GITHUB_TOKEN={'c3' * 10} && gh pr list",
            f"Bash: export GITHUB_{WITHHELD} && gh pr list",
        ),
        (
            "PostToolUseFailure",
            "Bash: fatal: could not read from https://deploy:hunter2hunter2@git.example.com/r.git",
            f"Bash: fatal: could not read from {WITHHELD}git.example.com/r.git",
        ),
        # A private key cannot be cut out span by span: the whole text goes.
        (
            "PreToolUse",
            f"Bash: printf '{PEM_HEADER}\\nb3BlbnNzaC1rZXktdjEAAAAA' > id_test",
            WITHHELD,
        ),
        (
            "Notification",
            "Claude needs your input: set password: hunter2hunter2 to continue",
            f"Claude needs your input: set {WITHHELD} to continue",
        ),
        (
            "Stop",
            f"Done. I called the API with {API_KEY} and it answered.",
            f"Done. I called the API with {WITHHELD} and it answered.",
        ),
        (
            "UserPromptSubmit",
            f"push with {GITHUB_TOKEN} please",
            f"push with {WITHHELD} please",
        ),
    ],
    ids=[
        "token-argument",
        "authorization-header",
        "cloud-key",
        "password-flag",
        "export-token",
        "url-credentials",
        "private-key",
        "notification",
        "stop",
        "prompt",
    ],
)
def test_a_credential_in_the_message_is_redacted_before_it_is_stored(
    user_client: TestClient, settings: Settings, hook: str, message: str, expected: str
) -> None:
    event = _post(user_client, hook_event_name=hook, message=message)

    assert _stored(settings, event) == (expected, expected)


@pytest.mark.parametrize(
    "message",
    [
        "Bash: uv run pytest -q tests/test_events.py",
        "Edit: /home/dev/beacon/src/żółw.py  ",
        "Bash: export API_TOKEN=${TOKEN} && make deploy",
        'Bash: curl -H "Authorization: Bearer $TOKEN" https://api.example.com',
        "Bash: gh auth login --with-token <your token>",
        "Notification: paste token: <your token> into the prompt",
    ],
    ids=["benign", "non-ascii", "env-reference", "shell-variable", "angle-placeholder", "prose"],
)
def test_text_without_a_credential_is_stored_byte_for_byte(
    user_client: TestClient, settings: Settings, message: str
) -> None:
    event = _post(user_client, hook_event_name="PreToolUse", message=message)

    assert _stored(settings, event) == (message, message)


def test_an_event_without_a_message_stays_without_one(
    user_client: TestClient, settings: Settings
) -> None:
    event = _post(user_client, hook_event_name="StopFailure", message=None)

    assert _stored(settings, event) == (None, None)


def test_a_credential_in_a_transcript_turn_is_redacted(
    user_client: TestClient, settings: Settings
) -> None:
    transcript = [
        {"role": "user", "text": f"use {GITHUB_TOKEN} for the release"},
        {"role": "assistant", "text": "Released."},
    ]

    event = _post(user_client, hook_event_name="Stop", transcript=transcript)

    [row] = fetch(
        settings, "SELECT transcript FROM events WHERE event_id = :id", id=event["event_id"]
    )
    assert row.transcript == [
        {"role": "user", "text": f"use {WITHHELD} for the release"},
        {"role": "assistant", "text": "Released."},
    ]


def test_an_oversize_message_is_redacted_and_truncated(
    user_client: TestClient, settings: Settings
) -> None:
    message = f"Bash: deploy --token={'d4' * 10} " + "x" * 10_000

    event = _post(user_client, hook_event_name="Notification", message=message)

    # Cut to the limit, ending in the cut marker, and the secret is gone.
    expected = (f"Bash: deploy --{WITHHELD} " + "x" * 10_000)[:7999] + "…"
    assert _stored(settings, event) == (expected, expected)


def test_a_secret_in_a_long_finished_answer_is_still_redacted(
    user_client: TestClient, settings: Settings
) -> None:
    # The 8000-character limit applies to the whole answer: a secret deep inside is replaced.
    message = "Done.\n" + "x" * 5000 + f"\nexport GITHUB_TOKEN={GITHUB_TOKEN}\n" + "y" * 2000

    event = _post(user_client, hook_event_name="Stop", status="idle", message=message)

    last_message, stored = _stored(settings, event)
    assert last_message == stored
    assert stored is not None
    assert GITHUB_TOKEN not in stored
    assert WITHHELD in stored
    assert stored.startswith("Done.\n" + "x" * 5000)
    assert stored.endswith("y" * 2000)


def test_redaction_never_makes_a_message_longer_than_the_limit(
    user_client: TestClient, settings: Settings
) -> None:
    # Each short secret becomes the longer marker.
    message = " ".join(["password=hunter2"] * 600)[:8000]

    event = _post(user_client, hook_event_name="Notification", message=message)

    last_message, stored = _stored(settings, event)
    assert last_message == stored
    assert stored is not None
    assert len(stored) == 8000
    assert stored.endswith("…")
    assert "hunter2" not in stored


def test_redact_text_marks_a_cut_and_keeps_a_text_that_fits() -> None:
    assert redact_text("a" * 20, 10) == "a" * 9 + "…"
    assert redact_text("a" * 10, 10) == "a" * 10
    assert redact_text("Bash: ls", 10) == "Bash: ls"


def test_a_text_that_is_replaced_entirely_is_not_cut() -> None:
    assert redact_text(f"{PEM_HEADER}\n" + "A" * 9000, 8000) == WITHHELD


# What the reporter's cut can leave of a secret: too short for any rule, so the end of the text
# would be kept as it is. Each is cut right after the last character shown.
CUT_SECRETS = [
    pytest.param("ghp_aB3dE5gH7j", id="github-token"),
    pytest.param("github_pat_11AB", id="github-pat"),
    pytest.param("sk-proj-abc1", id="api-key"),
    pytest.param("xoxb-1234", id="slack-token"),
    pytest.param("AKIAIOSFODNN7", id="aws-key"),
    pytest.param("AIzaSyA-ab", id="google-key"),
    pytest.param("eyJhbGciOiJIUzI1", id="jwt-header"),
    pytest.param("eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIx", id="jwt-payload"),
    pytest.param("Bearer abcDEF123", id="bearer-value"),
    pytest.param("Bearer ", id="bearer-keyword-only"),
    pytest.param("password=hunt", id="password-assignment"),
    pytest.param("export GITHUB_TOKEN=ghp_aB", id="token-assignment"),
    pytest.param("postgres://user:hunter2", id="url-password"),
]


@pytest.mark.parametrize("fragment", CUT_SECRETS)
def test_a_secret_the_cut_interrupted_leaves_nothing_behind(fragment: str) -> None:
    # A long message, as the reporter sends it: all of it prose, cut inside a secret.
    prose = "Ran the deploy and found " * 300

    redacted = redact_text(prose + fragment + "…", 8000)

    # What is left of the secret is replaced (from its start: a keyword goes with its value),
    # the cut mark stays, and nothing before it is touched.
    assert redacted.endswith(WITHHELD + "…")
    assert redacted.startswith(prose)
    assert len(redacted) <= 8000


@pytest.mark.parametrize("fragment", CUT_SECRETS)
def test_withholding_a_cut_secret_is_idempotent(fragment: str) -> None:
    once = redact_text("Found it: " + fragment + "…", 8000)

    assert redact_text(once, 8000) == once


@pytest.mark.parametrize(
    "text",
    [
        "I thought about it…",
        "Done. The tests pass and the build is green…",
        "Next, see https://example.com/docs/setup…",
        "The password…",  # a keyword without a value
        "Ran the task-runner…",  # "sk-" inside a word is not a prefix
        "x" * 500 + "…",
    ],
)
def test_ordinary_text_ending_in_the_cut_mark_is_unchanged(text: str) -> None:
    assert redact_text(text, 8000) == text


def test_a_word_that_looks_like_a_secret_is_kept_where_the_text_is_not_cut() -> None:
    # The tail rule runs only for a text that ends in the cut mark.
    for text in ("Ran ghp_aB3dE5gH7j", "Bearer ", "password=hunt"):
        assert redact_text(text, 8000) == text


def test_a_secret_the_server_cut_is_withheld_too(
    user_client: TestClient, settings: Settings
) -> None:
    # The message is longer than the limit, so the server cuts it (no reporter involved) and the
    # cut falls inside the token.
    token = "ghp_" + "a1" * 20
    before = "y " * 3993 + " "  # 7987 characters, so 12 of the token's characters stay
    message = before + token

    event = _post(user_client, hook_event_name="Stop", status="idle", message=message)

    last_message, stored = _stored(settings, event)
    # The marker is longer than what is left of the token, so the text is cut once more.
    assert last_message == stored == (before + WITHHELD + "…")[:7999] + "…"
    assert stored is not None
    assert "ghp_" not in stored


def test_a_retried_post_with_a_credential_is_still_stored_once(
    user_client: TestClient, settings: Settings
) -> None:
    event = make_event(hook_event_name="PreToolUse", message=f"Bash: echo {GITHUB_TOKEN}")

    statuses = [
        user_client.post("/events", json=event, headers=auth_for(event)).status_code
        for _ in range(2)
    ]

    assert statuses == [204, 204]
    rows = fetch(settings, "SELECT message FROM events WHERE event_id = :id", id=event["event_id"])
    assert [row.message for row in rows] == [f"Bash: echo {WITHHELD}"]


def test_an_older_event_with_a_credential_does_not_replace_the_newer_message(
    user_client: TestClient, settings: Settings
) -> None:
    now = datetime.now(UTC)
    _post(user_client, hook_event_name="Stop", message="All done.", timestamp=now.isoformat())
    late = _post(
        user_client,
        hook_event_name="PreToolUse",
        message=f"Bash: echo {GITHUB_TOKEN}",
        timestamp=(now - timedelta(seconds=5)).isoformat(),
    )

    assert _stored(settings, late) == ("All done.", f"Bash: echo {WITHHELD}")


def test_the_live_stream_carries_only_the_redacted_message(user_client: TestClient) -> None:
    with live_stream(user_client) as next_message:
        _post(user_client, hook_event_name="PreToolUse", message=f"Bash: echo {GITHUB_TOKEN}")
        message = next_message()

    assert message["session"]["last_message"] == f"Bash: echo {WITHHELD}"
    assert GITHUB_TOKEN not in str(message)


def test_the_panel_reads_only_the_redacted_message(user_client: TestClient) -> None:
    _post(user_client, hook_event_name="PreToolUse", message=f"Bash: echo {GITHUB_TOKEN}")

    response = user_client.get("/api/sessions/session-1")

    assert response.status_code == 200
    body = response.json()
    assert body["last_message"] == f"Bash: echo {WITHHELD}"
    assert [e["message"] for e in body["recent_events"]] == [f"Bash: echo {WITHHELD}"]


def test_a_text_that_cannot_be_scanned_is_withheld_and_the_event_kept(
    user_client: TestClient, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(text: str, rules: Any = None) -> str:
        raise RuntimeError("scanner failure")

    monkeypatch.setattr(secret_scan, "redact", broken)

    event = _post(
        user_client,
        hook_event_name="Stop",
        message="Bash: anything at all",
        transcript=[{"role": "user", "text": "anything"}],
        tmux={"target": "main:0.0", "capture": "$ ls"},
    )

    assert _stored(settings, event) == (WITHHELD, WITHHELD)
    [row] = fetch(
        settings,
        "SELECT transcript, tmux FROM events WHERE event_id = :id",
        id=event["event_id"],
    )
    assert row.transcript == [{"role": "user", "text": WITHHELD}]
    assert row.tmux == {"target": "main:0.0", "capture": WITHHELD}


@pytest.mark.parametrize(
    ("capture", "expected"),
    [
        (
            f"$ ls\nsrc  tests\n$ gh auth login --with-token {GITHUB_TOKEN}\n$ ",
            f"$ ls\nsrc  tests\n$ gh auth login --with-token {WITHHELD}\n$ ",
        ),
        ("$ uv run pytest -q\n12 passed\n$ ", "$ uv run pytest -q\n12 passed\n$ "),
    ],
    ids=["credential-line", "benign"],
)
def test_a_tmux_capture_is_stored_redacted(
    user_client: TestClient, settings: Settings, capture: str, expected: str
) -> None:
    event = _post(
        user_client,
        hook_event_name="Notification",
        message="Claude is waiting for your input",
        tmux={"target": "main:0.0", "capture": capture},
    )

    [row] = fetch(settings, "SELECT tmux FROM events WHERE event_id = :id", id=event["event_id"])
    assert row.tmux == {"target": "main:0.0", "capture": expected}
