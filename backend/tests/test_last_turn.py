"""A session remembers its newest *turn*: a prompt or a final answer.

Tool events change ``last_message`` all the time; the ``last_turn_*`` columns
only move for ``UserPromptSubmit`` and ``Stop`` events with a message, so the
monitor can show what the session is doing. Each test posts real events.
"""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from beacon.config import Settings
from beacon.secret_scan import WITHHELD
from tests.board_helpers import fetch
from tests.conftest import live_stream, post_event

# A synthetic value built from repeated characters, not a real credential.
GITHUB_TOKEN = "ghp_" + "a1" * 20


def _turn(client: TestClient, session_id: str = "session-1") -> tuple[Any, Any, Any]:
    """(kind, message, at) from the session's detail."""
    detail = client.get(f"/api/sessions/{session_id}").json()
    return detail["last_turn_kind"], detail["last_turn_message"], detail["last_turn_at"]


def test_a_prompt_becomes_the_last_turn(user_client: TestClient) -> None:
    at = datetime.now(UTC)
    post_event(
        user_client,
        hook_event_name="UserPromptSubmit",
        message="fix the tests",
        timestamp=at.isoformat(),
    )

    kind, message, turn_at = _turn(user_client)

    assert (kind, message) == ("prompt", "fix the tests")
    assert datetime.fromisoformat(turn_at) == at


def test_a_final_answer_replaces_the_prompt(user_client: TestClient) -> None:
    now = datetime.now(UTC)
    post_event(
        user_client,
        hook_event_name="UserPromptSubmit",
        message="fix the tests",
        timestamp=now.isoformat(),
    )
    answer_at = now + timedelta(seconds=5)
    post_event(
        user_client,
        hook_event_name="Stop",
        status="idle",
        message="Tests fixed.",
        timestamp=answer_at.isoformat(),
    )

    kind, message, turn_at = _turn(user_client)

    assert (kind, message) == ("finished", "Tests fixed.")
    assert datetime.fromisoformat(turn_at) == answer_at


def test_a_tool_event_changes_the_last_message_but_not_the_last_turn(
    user_client: TestClient,
) -> None:
    now = datetime.now(UTC)
    post_event(
        user_client,
        hook_event_name="UserPromptSubmit",
        message="fix the tests",
        timestamp=now.isoformat(),
    )
    post_event(
        user_client,
        hook_event_name="PreToolUse",
        message="Bash: uv run pytest",
        timestamp=(now + timedelta(seconds=1)).isoformat(),
    )

    detail = user_client.get("/api/sessions/session-1").json()

    assert detail["last_message"] == "Bash: uv run pytest"
    assert (detail["last_turn_kind"], detail["last_turn_message"]) == ("prompt", "fix the tests")


def test_a_late_older_stop_does_not_replace_a_newer_prompt(user_client: TestClient) -> None:
    now = datetime.now(UTC)
    post_event(
        user_client,
        hook_event_name="UserPromptSubmit",
        message="next question",
        timestamp=now.isoformat(),
    )
    post_event(
        user_client,
        hook_event_name="Stop",
        status="idle",
        message="old answer",
        timestamp=(now - timedelta(seconds=30)).isoformat(),
    )

    kind, message, turn_at = _turn(user_client)

    assert (kind, message) == ("prompt", "next question")
    assert datetime.fromisoformat(turn_at) == now


@pytest.mark.parametrize("message", ["", "  \n\t ", None], ids=["empty", "blank", "missing"])
def test_a_stop_without_words_does_not_replace_the_last_turn(
    user_client: TestClient, message: str | None
) -> None:
    now = datetime.now(UTC)
    post_event(
        user_client,
        hook_event_name="UserPromptSubmit",
        message="fix the tests",
        timestamp=now.isoformat(),
    )
    post_event(
        user_client,
        hook_event_name="Stop",
        status="idle",
        message=message,
        timestamp=(now + timedelta(seconds=5)).isoformat(),
    )

    kind, message_now, _ = _turn(user_client)

    assert (kind, message_now) == ("prompt", "fix the tests")


@pytest.mark.parametrize("hook", ["UserPromptSubmit", "Stop"])
def test_a_first_event_that_is_a_turn_without_words_leaves_no_turn(
    user_client: TestClient, hook: str
) -> None:
    post_event(user_client, hook_event_name=hook, message="   ")

    assert _turn(user_client) == (None, None, None)


def test_a_secret_in_a_prompt_is_redacted_in_the_last_turn(
    user_client: TestClient, settings: Settings
) -> None:
    post_event(
        user_client, hook_event_name="UserPromptSubmit", message=f"use {GITHUB_TOKEN} please"
    )

    [row] = fetch(settings, "SELECT last_turn_message FROM sessions")

    assert GITHUB_TOKEN not in row.last_turn_message
    assert WITHHELD in row.last_turn_message
    [stored] = fetch(settings, "SELECT message FROM events")
    assert row.last_turn_message == stored.message


def test_a_message_over_the_limit_is_cut_with_the_marker(user_client: TestClient) -> None:
    post_event(user_client, hook_event_name="Stop", status="idle", message="x" * 10_000)

    _, message, _ = _turn(user_client)

    assert message == "x" * 7999 + "…"


def test_the_list_clips_the_last_turn_message_and_the_detail_does_not(
    user_client: TestClient,
) -> None:
    message = "y" * 5000
    post_event(user_client, hook_event_name="Stop", status="idle", message=message)

    [listed] = user_client.get("/api/sessions").json()

    assert listed["last_turn_message"] == "y" * 599 + "…"
    assert _turn(user_client)[1] == message


def test_the_live_update_carries_the_clipped_last_turn(user_client: TestClient) -> None:
    with live_stream(user_client) as next_message:
        post_event(user_client, hook_event_name="Stop", status="idle", message="w" * 5000)
        message = next_message()

    assert message["session"]["last_turn_message"] == "w" * 599 + "…"
    assert message["session"]["last_turn_kind"] == "finished"


def test_a_session_with_no_turn_yet_has_nulls_in_the_list_and_the_detail(
    user_client: TestClient,
) -> None:
    post_event(user_client, hook_event_name="PreToolUse", message="Bash: ls")

    [listed] = user_client.get("/api/sessions").json()

    for body in (listed, user_client.get("/api/sessions/session-1").json()):
        assert body["last_turn_kind"] is None
        assert body["last_turn_message"] is None
        assert body["last_turn_at"] is None


def test_a_session_first_seen_through_a_tool_event_takes_its_first_turn(
    user_client: TestClient,
) -> None:
    now = datetime.now(UTC)
    post_event(
        user_client,
        hook_event_name="PreToolUse",
        message="Bash: ls",
        timestamp=now.isoformat(),
    )
    post_event(
        user_client,
        hook_event_name="UserPromptSubmit",
        message="fix the tests",
        timestamp=(now + timedelta(seconds=1)).isoformat(),
    )

    kind, message, _ = _turn(user_client)

    assert (kind, message) == ("prompt", "fix the tests")


def test_a_turn_from_a_clock_running_ahead_is_stored_clamped(user_client: TestClient) -> None:
    post_event(
        user_client,
        hook_event_name="UserPromptSubmit",
        message="from the future",
        timestamp=(datetime.now(UTC) + timedelta(days=30)).isoformat(),
    )

    detail = user_client.get("/api/sessions/session-1").json()

    # The same clamp as last_event_at, so the next real turn is not pinned out.
    assert detail["last_turn_at"] == detail["last_event_at"]
    assert datetime.fromisoformat(detail["last_turn_at"]) < datetime.now(UTC) + timedelta(days=1)
