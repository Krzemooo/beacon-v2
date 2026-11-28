"""The task state machine (domain/tasks.py): pure rules, no database."""

import pytest

from beacon.domain.tasks import (
    HELD_TASK_STATUSES,
    OUTCOME_FOR_STATUS,
    TASK_TRANSITIONS,
    TERMINAL_TASK_STATUSES,
    AssignmentOutcome,
    TaskStatus,
    can_move,
)


def test_every_status_has_a_row_in_the_table() -> None:
    assert set(TASK_TRANSITIONS) == set(TaskStatus)


@pytest.mark.parametrize("status", sorted(TERMINAL_TASK_STATUSES))
def test_terminal_states_have_no_exits(status: TaskStatus) -> None:
    assert TASK_TRANSITIONS[status] == frozenset()


def test_held_states_are_exactly_the_ones_with_a_session() -> None:
    assert {
        TaskStatus.ASSIGNED,
        TaskStatus.IN_PROGRESS,
        TaskStatus.BLOCKED,
    } == HELD_TASK_STATUSES
    # Review ends the attempt in v2: the sweep must never requeue a task
    # that is waiting for a human.
    assert TaskStatus.REVIEW not in HELD_TASK_STATUSES


@pytest.mark.parametrize("status", sorted(HELD_TASK_STATUSES))
def test_every_held_state_can_be_released_and_can_report_done(status: TaskStatus) -> None:
    assert can_move(status, TaskStatus.QUEUED)
    assert can_move(status, TaskStatus.REVIEW)
    assert can_move(status, TaskStatus.FAILED)
    assert can_move(status, TaskStatus.CANCELLED)


def test_the_only_way_into_a_held_state_is_assignment() -> None:
    """Every held task has a live lease, so nothing outside the held states
    may move into one except queued -> assigned (which takes the lease)."""
    for current, targets in TASK_TRANSITIONS.items():
        if current in HELD_TASK_STATUSES:
            continue
        held_targets = targets & HELD_TASK_STATUSES
        if current is TaskStatus.QUEUED:
            assert held_targets == {TaskStatus.ASSIGNED}
        else:
            assert held_targets == frozenset(), current


def test_retry_is_failed_to_queued() -> None:
    assert can_move(TaskStatus.FAILED, TaskStatus.QUEUED)
    assert not can_move(TaskStatus.DONE, TaskStatus.QUEUED)


def test_staying_put_is_not_a_move() -> None:
    assert not any(status in TASK_TRANSITIONS[status] for status in TaskStatus)


def test_every_way_out_of_a_held_state_has_an_outcome() -> None:
    exits = {t for s in HELD_TASK_STATUSES for t in TASK_TRANSITIONS[s]} - HELD_TASK_STATUSES
    assert exits == set(OUTCOME_FOR_STATUS)
    assert all(isinstance(o, AssignmentOutcome) for o in OUTCOME_FOR_STATUS.values())
