from datetime import UTC, datetime, timedelta

import pytest

from beacon.domain.status import (
    SessionStatus,
    StaleThresholds,
    effective_stale_after,
    is_alerting,
    is_stale,
    status_for,
    turn_kind_for,
)

NOW = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)
FIFTEEN_MINUTES = timedelta(minutes=15)


@pytest.mark.parametrize(
    ("hook", "expected"),
    [
        ("SessionStart", SessionStatus.IDLE),
        ("UserPromptSubmit", SessionStatus.WORKING),
        ("PreToolUse", SessionStatus.WORKING),
        ("PostToolUseFailure", SessionStatus.ERROR),
        ("Notification", SessionStatus.WAITING),
        ("PermissionRequest", SessionStatus.WAITING),
        ("Stop", SessionStatus.IDLE),
        ("SessionEnd", SessionStatus.DONE),
    ],
)
def test_known_hooks_decide_the_status(hook: str, expected: SessionStatus) -> None:
    # The reported status is deliberately wrong: the hook must win.
    wrong = SessionStatus.IDLE if expected is SessionStatus.ERROR else SessionStatus.ERROR
    assert status_for(hook, wrong) is expected


def test_unknown_or_missing_hook_falls_back_to_the_reported_status() -> None:
    assert status_for("SomeFutureHook", SessionStatus.WAITING) is SessionStatus.WAITING
    assert status_for(None, SessionStatus.WORKING) is SessionStatus.WORKING


@pytest.mark.parametrize(
    ("hook", "expected"),
    [
        ("UserPromptSubmit", "prompt"),
        ("Stop", "finished"),
        ("PreToolUse", None),
        ("Notification", None),
        ("StopFailure", None),
        ("SomeFutureHook", None),
        (None, None),
    ],
)
def test_only_a_prompt_and_a_stop_are_turns(hook: str | None, expected: str | None) -> None:
    assert turn_kind_for(hook) == expected


def test_stale_after_the_threshold_but_not_before() -> None:
    fresh = NOW - timedelta(minutes=14)
    old = NOW - timedelta(minutes=16)
    assert not is_stale(SessionStatus.WORKING, fresh, NOW, FIFTEEN_MINUTES)
    assert is_stale(SessionStatus.WORKING, old, NOW, FIFTEEN_MINUTES)


def test_a_finished_session_is_never_stale() -> None:
    long_ago = NOW - timedelta(days=3)
    assert not is_stale(SessionStatus.DONE, long_ago, NOW, FIFTEEN_MINUTES)


def test_only_alert_statuses_alert() -> None:
    assert not is_alerting(SessionStatus.WORKING, NOW, None)
    assert not is_alerting(SessionStatus.IDLE, NOW, None)
    assert is_alerting(SessionStatus.WAITING, NOW, None)
    assert is_alerting(SessionStatus.ERROR, NOW, None)
    assert is_alerting(SessionStatus.DONE, NOW, None)


def test_ack_silences_until_the_next_event() -> None:
    event_at = NOW
    assert not is_alerting(SessionStatus.WAITING, event_at, acked_at=NOW + timedelta(seconds=1))
    # A newer event than the ack brings the alert back.
    assert is_alerting(
        SessionStatus.WAITING, event_at + timedelta(seconds=2), acked_at=NOW + timedelta(seconds=1)
    )


def test_a_project_setting_overrides_the_server_default() -> None:
    assert effective_stale_after(300, FIFTEEN_MINUTES) == timedelta(seconds=300)


def test_a_project_without_a_setting_uses_the_server_default() -> None:
    assert effective_stale_after(None, FIFTEEN_MINUTES) == FIFTEEN_MINUTES


def test_thresholds_per_project_fall_back_to_the_default() -> None:
    thresholds = StaleThresholds(default=FIFTEEN_MINUTES, overrides={"fast": 60})

    assert thresholds.for_project("fast") == timedelta(seconds=60)
    # A project that has no setting, and a session that has no project.
    assert thresholds.for_project("other") == FIFTEEN_MINUTES
    assert thresholds.for_project(None) == FIFTEEN_MINUTES
