"""The Board's services (board/service.py) against a real database.

Ported from v1's tests/test_tasks.py; the rules are the same, the stack is
async SQLAlchemy on Postgres, and v2 adds the project check, the stale check
and one live task per session.
"""

import asyncio
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.auth.principals import ORCHESTRATOR, OWNER, Principal
from beacon.board import grants, service
from beacon.config import Settings
from beacon.domain.status import SessionStatus
from beacon.domain.tasks import TaskStatus
from beacon.errors import Conflict, DomainError, Forbidden, Invalid, NotFound
from tests.board_helpers import (
    add_project,
    add_session,
    assign,
    create,
    fetch,
    in_db,
    run_db,
    session_principal,
    task_row,
)


def _status(settings: Settings, task_id: str, status: TaskStatus, result: str | None = None) -> Any:
    async def go(db: AsyncSession) -> Any:
        return await service.set_task_status(db, OWNER, task_id, status, result, settings=settings)

    return run_db(settings, go)


def _release(settings: Settings, task_id: str) -> Any:
    async def go(db: AsyncSession) -> Any:
        return await service.release_task(db, OWNER, task_id, settings=settings)

    return run_db(settings, go)


def _report(settings: Settings, outcome: Any, result: str, session_id: str = "s1") -> Any:
    async def go(db: AsyncSession) -> Any:
        return await service.report_result(
            db, session_principal(session_id), outcome, result, settings=settings
        )

    return run_db(settings, go)


def _patch(settings: Settings, task_id: str, actor: Principal = OWNER, **fields: Any) -> Any:
    async def go(db: AsyncSession) -> Any:
        return await service.update_task(db, actor, task_id, service.TaskPatch(**fields))

    return run_db(settings, go)


def _outcomes(settings: Settings, task_id: str) -> list[str | None]:
    rows = fetch(
        settings,
        "SELECT outcome FROM assignments WHERE task_id = :t ORDER BY claimed_at",
        t=task_id,
    )
    return [row.outcome for row in rows]


# --- create and list -----------------------------------------------------------


def test_a_new_task_is_queued_and_audited(settings: Settings) -> None:
    task_id = create(settings)
    task = task_row(settings, task_id)
    assert task.status is TaskStatus.QUEUED
    assert (task.attempts, task.max_attempts) == (0, 3)
    assert (task.created_by_kind, task.created_by_id) == ("human", "owner")
    audit = fetch(settings, "SELECT actor_kind, action, target FROM audit")
    assert [tuple(row) for row in audit] == [("human", "task.create", task_id)]


def test_the_board_is_priority_first_then_fifo(settings: Settings) -> None:
    low = create(settings, title="low", priority=0)
    high = create(settings, title="high", priority=5)
    low_later = create(settings, title="low later", priority=0)

    async def go(db: AsyncSession) -> list[str]:
        tasks, _ = await service.list_tasks(db)
        return [t.task_id for t in tasks]

    assert run_db(settings, go) == [high, low, low_later]


def test_title_is_one_line_and_blank_text_is_refused() -> None:
    spec = service.TaskSpec(title="  two\nlines  ", brief="b")
    assert spec.title == "two lines"
    with pytest.raises(ValueError):
        service.TaskSpec(title=" \n ", brief="b")
    with pytest.raises(ValueError):
        service.TaskSpec(title="t", brief="   ")
    with pytest.raises(ValueError):
        service.TaskSpec(title="t", brief="x" * (service.MAX_BRIEF + 1))


def test_an_unknown_project_or_dependency_is_not_found(settings: Settings) -> None:
    with pytest.raises(NotFound):
        create(settings, project_id="nope")
    with pytest.raises(NotFound):
        create(settings, depends_on="nope")


def test_only_board_actors_may_create(settings: Settings) -> None:
    with pytest.raises(Forbidden):
        create(settings, actor=session_principal())
    with pytest.raises(Forbidden):
        create(settings, actor=Principal(kind="machine", id="m1"))
    assert create(settings, actor=ORCHESTRATOR)


def test_an_orchestrator_cannot_grant_tools(settings: Settings) -> None:
    with pytest.raises(Forbidden):
        create(settings, actor=ORCHESTRATOR, permitted_tools=["Bash"])
    task_id = create(settings, actor=ORCHESTRATOR)
    with pytest.raises(Forbidden):
        _patch(settings, task_id, actor=ORCHESTRATOR, permitted_tools=["Bash"])
    # Not touching the tools is fine.
    _patch(settings, task_id, actor=ORCHESTRATOR, title="renamed")


def test_permitted_tools_are_stored_sorted_and_unique(settings: Settings) -> None:
    task_id = create(settings, permitted_tools=["Edit", " Bash", "Edit"])
    assert task_row(settings, task_id).permitted_tools == ["Bash", "Edit"]
    empty = create(settings, permitted_tools=[])
    assert task_row(settings, empty).permitted_tools == []
    assert task_row(settings, create(settings)).permitted_tools is None


# --- normalise_tools -------------------------------------------------------------


@pytest.mark.parametrize(
    "bad",
    ["*", "all", "ANY", "Everything", "Bash*", "Bash(rm:*)", "Ba sh", "", "1Bash", "Ba\nsh", "*:*"],
)
def test_no_spelling_of_allow_everything_and_no_patterns(bad: str) -> None:
    with pytest.raises(Invalid):
        grants.normalise_tools([bad])


def test_a_trailing_newline_is_not_a_tool_name() -> None:
    # `$` in a regex also matches before a final newline; fullmatch does not.
    with pytest.raises(Invalid):
        grants.check_tool("Bash\n")


def test_tool_names_as_claude_code_spells_them() -> None:
    tools = ["Bash", "WebFetch", "mcp__github__create_issue", "mcp__my-kb__search"]
    assert grants.normalise_tools(tools) == sorted(tools)


def test_none_and_empty_stay_distinct() -> None:
    assert grants.normalise_tools(None) is None
    assert grants.normalise_tools([]) == []


def test_unreadable_stored_tools_grant_nothing() -> None:
    assert grants.parse_tools("Bash") == []
    assert grants.parse_tools({"Bash": True}) == []
    assert grants.parse_tools(["Bash", 3, "*"]) == ["Bash"]


# --- update ----------------------------------------------------------------------


def test_an_empty_patch_changes_and_audits_nothing(settings: Settings) -> None:
    task_id = create(settings)
    before = task_row(settings, task_id).updated_at
    _patch(settings, task_id)
    _patch(settings, task_id, title="Fix the flaky test")  # same value
    assert task_row(settings, task_id).updated_at == before
    assert len(fetch(settings, "SELECT 1 FROM audit WHERE action = 'task.update'")) == 0


def test_a_patch_changes_only_what_was_sent(settings: Settings) -> None:
    task_id = create(settings, acceptance="tests pass", machine="mac-mini")
    _patch(settings, task_id, priority=3, acceptance=None)
    task = task_row(settings, task_id)
    assert (task.priority, task.acceptance, task.machine) == (3, None, "mac-mini")


def test_required_fields_cannot_be_cleared(settings: Settings) -> None:
    task_id = create(settings)
    for name in ("title", "brief", "priority", "max_attempts"):
        with pytest.raises(Invalid):
            _patch(settings, task_id, **{name: None})


def test_a_dependency_cycle_is_refused(settings: Settings) -> None:
    a = create(settings, title="a")
    b = create(settings, title="b", depends_on=a)
    with pytest.raises(Invalid):
        _patch(settings, a, depends_on=b)
    with pytest.raises(Invalid):
        _patch(settings, a, depends_on=a)


# --- assign ----------------------------------------------------------------------


def test_assign_takes_a_lease_and_counts_an_attempt(settings: Settings) -> None:
    add_session(settings)
    task_id = create(settings)
    assign(settings, task_id)
    task = task_row(settings, task_id)
    assert (task.status, task.attempts) == (TaskStatus.ASSIGNED, 1)
    live = fetch(settings, "SELECT session_id, machine FROM assignments WHERE released_at IS NULL")
    assert [tuple(r) for r in live] == [("s1", "mac-mini")]


@pytest.mark.parametrize(
    ("session", "task", "message"),
    [
        ({"status": SessionStatus.DONE}, {}, "ended"),
        ({"seen_ago": timedelta(hours=1)}, {}, "stale"),
        ({"machine": "other-box"}, {"machine": "mac-mini"}, "pinned to machine"),
        ({}, {"project_id": "p1"}, "different project"),
    ],
)
def test_assign_refuses_the_wrong_session(
    settings: Settings, session: dict[str, Any], task: dict[str, Any], message: str
) -> None:
    add_project(settings)
    add_session(settings, **session)
    task_id = create(settings, **task)
    with pytest.raises(Conflict, match=message):
        assign(settings, task_id)
    assert task_row(settings, task_id).status is TaskStatus.QUEUED


def test_assign_to_an_unknown_session_is_not_found(settings: Settings) -> None:
    task_id = create(settings)
    with pytest.raises(NotFound):
        assign(settings, task_id, "ghost")


def test_a_matching_project_is_accepted(settings: Settings) -> None:
    add_project(settings)
    add_session(settings, project_id="p1")
    task_id = create(settings, project_id="p1")
    assign(settings, task_id)
    assert task_row(settings, task_id).status is TaskStatus.ASSIGNED


def test_dependency_must_be_done_at_assign_time(settings: Settings) -> None:
    add_session(settings)
    add_session(settings, "s2")
    first = create(settings, title="first")
    second = create(settings, title="second", depends_on=first)
    with pytest.raises(Conflict, match="not done"):
        assign(settings, second)
    assign(settings, first, "s2")
    _status(settings, first, TaskStatus.IN_PROGRESS)
    _status(settings, first, TaskStatus.DONE)
    assign(settings, second)


def test_only_a_queued_task_can_be_assigned(settings: Settings) -> None:
    add_session(settings)
    add_session(settings, "s2")
    task_id = create(settings)
    assign(settings, task_id)
    with pytest.raises(Conflict, match="only a queued task"):
        assign(settings, task_id, "s2")


def test_max_attempts_bounds_the_retries(settings: Settings) -> None:
    add_session(settings)
    task_id = create(settings, max_attempts=1)
    assign(settings, task_id)
    _release(settings, task_id)
    with pytest.raises(Conflict, match="already attempted 1 times"):
        assign(settings, task_id)


def test_release_keeps_the_attempt_and_records_the_outcome(settings: Settings) -> None:
    add_session(settings)
    task_id = create(settings)
    assign(settings, task_id)
    _release(settings, task_id)
    task = task_row(settings, task_id)
    assert (task.status, task.attempts) == (TaskStatus.QUEUED, 1)
    assert _outcomes(settings, task_id) == ["released"]
    with pytest.raises(Conflict, match="not held"):
        _release(settings, task_id)


def test_a_session_holds_at_most_one_task(settings: Settings) -> None:
    add_session(settings)
    first = create(settings, title="first")
    second = create(settings, title="second")
    assign(settings, first)
    with pytest.raises(Conflict, match="already holds task"):
        assign(settings, second)
    assert task_row(settings, second).status is TaskStatus.QUEUED


async def _assign_concurrently(settings: Settings, pairs: list[tuple[str, str]]) -> list[bool]:
    async def one(task_id: str, session_id: str) -> bool:
        async def go(db: AsyncSession) -> None:
            await service.assign_task(db, OWNER, task_id, session_id, settings=settings)

        try:
            await in_db(settings, go)
        except DomainError:
            return False
        return True

    return list(await asyncio.gather(*(one(t, s) for t, s in pairs)))


def test_two_concurrent_assigns_of_one_task_exactly_one_wins(settings: Settings) -> None:
    add_session(settings)
    add_session(settings, "s2")
    task_id = create(settings)
    won = asyncio.run(_assign_concurrently(settings, [(task_id, "s1"), (task_id, "s2")]))
    assert sorted(won) == [False, True]
    assert len(fetch(settings, "SELECT 1 FROM assignments")) == 1
    assert task_row(settings, task_id).attempts == 1


def test_two_concurrent_tasks_for_one_session_exactly_one_wins(settings: Settings) -> None:
    add_session(settings)
    first = create(settings, title="first")
    second = create(settings, title="second")
    for _ in range(3):  # a race: try it a few times
        won = asyncio.run(_assign_concurrently(settings, [(first, "s1"), (second, "s1")]))
        assert sorted(won) == [False, True]
        statuses = {task_row(settings, t).status for t in (first, second)}
        # The loser's UPDATE was rolled back with its savepoint.
        assert statuses == {TaskStatus.ASSIGNED, TaskStatus.QUEUED}
        live = fetch(settings, "SELECT task_id FROM assignments WHERE released_at IS NULL")
        held = live[0].task_id
        _release(settings, held)


# --- status ----------------------------------------------------------------------


def test_an_illegal_move_names_the_allowed_ones(settings: Settings) -> None:
    task_id = create(settings)
    with pytest.raises(Conflict, match=r"allowed: assigned, cancelled"):
        _status(settings, task_id, TaskStatus.DONE)


def test_status_cannot_assign(settings: Settings) -> None:
    task_id = create(settings)
    with pytest.raises(Invalid):
        _status(settings, task_id, TaskStatus.ASSIGNED)


def test_reasserting_the_status_is_idempotent(settings: Settings) -> None:
    task_id = create(settings)
    _status(settings, task_id, TaskStatus.QUEUED)
    _status(settings, task_id, TaskStatus.QUEUED, result="noted")
    assert task_row(settings, task_id).result == "noted"
    actions = fetch(settings, "SELECT action FROM audit ORDER BY id")
    assert [r.action for r in actions] == ["task.create", "task.status"]


def test_a_held_to_held_move_keeps_the_lease(settings: Settings) -> None:
    add_session(settings)
    task_id = create(settings)
    assign(settings, task_id)
    _status(settings, task_id, TaskStatus.IN_PROGRESS)
    _status(settings, task_id, TaskStatus.BLOCKED)
    assert _outcomes(settings, task_id) == [None]


@pytest.mark.parametrize(
    ("target", "outcome"),
    [
        (TaskStatus.REVIEW, "review"),
        (TaskStatus.DONE, "done"),
        (TaskStatus.FAILED, "failed"),
        (TaskStatus.CANCELLED, "cancelled"),
        (TaskStatus.QUEUED, "released"),
    ],
)
def test_leaving_a_held_state_ends_the_attempt(
    settings: Settings, target: TaskStatus, outcome: str
) -> None:
    add_session(settings)
    task_id = create(settings)
    assign(settings, task_id)
    _status(settings, task_id, TaskStatus.IN_PROGRESS)
    _status(settings, task_id, target)
    assert _outcomes(settings, task_id) == [outcome]


def test_failed_can_be_retried(settings: Settings) -> None:
    add_session(settings)
    task_id = create(settings)
    assign(settings, task_id)
    _status(settings, task_id, TaskStatus.FAILED)
    _status(settings, task_id, TaskStatus.QUEUED)
    assign(settings, task_id)
    assert task_row(settings, task_id).attempts == 2


# --- report ----------------------------------------------------------------------


def test_done_from_a_session_goes_to_review(settings: Settings) -> None:
    add_session(settings)
    task_id = create(settings)
    assign(settings, task_id)
    task = _report(settings, "done", "fixed: a race in the fixture")
    assert task.status is TaskStatus.REVIEW
    assert task.result == "fixed: a race in the fixture"
    assert _outcomes(settings, task_id) == ["review"]
    audit = fetch(settings, "SELECT actor_kind, actor_id FROM audit WHERE action = 'task.report'")
    assert [tuple(r) for r in audit] == [("session", "s1")]


def test_blocked_keeps_the_lease_and_failed_ends_it(settings: Settings) -> None:
    add_session(settings)
    task_id = create(settings)
    assign(settings, task_id)
    assert _report(settings, "blocked", "need a key").status is TaskStatus.BLOCKED
    assert _outcomes(settings, task_id) == [None]
    assert _report(settings, "failed", "gave up").status is TaskStatus.FAILED
    assert _outcomes(settings, task_id) == ["failed"]


def test_a_session_without_a_task_cannot_report(settings: Settings) -> None:
    add_session(settings)
    with pytest.raises(NotFound):
        _report(settings, "done", "x")


def test_a_session_that_lost_its_lease_cannot_report(settings: Settings) -> None:
    add_session(settings)
    add_session(settings, "s2")
    task_id = create(settings)
    assign(settings, task_id)
    _release(settings, task_id)
    assign(settings, task_id, "s2")
    with pytest.raises(NotFound):
        _report(settings, "done", "x", session_id="s1")
    assert task_row(settings, task_id).status is TaskStatus.ASSIGNED


def test_only_a_session_can_report(settings: Settings) -> None:
    async def go(db: AsyncSession) -> Any:
        return await service.report_result(db, OWNER, "done", "x", settings=settings)

    with pytest.raises(Forbidden):
        run_db(settings, go)


def test_the_result_is_truncated(settings: Settings) -> None:
    add_session(settings)
    assign(settings, create(settings))
    task = _report(settings, "done", "x" * 9000)
    assert len(task.result) == service.MAX_RESULT


def test_the_board_shows_live_tasks_before_finished_ones(settings: Settings) -> None:
    # The list is capped. Finished tasks never leave the table, so ordering
    # them first would eventually push live work off the board.
    for number in range(3):
        _status(settings, create(settings, title=f"old {number}"), TaskStatus.CANCELLED)
    create(settings, title="live")

    async def go(db: AsyncSession) -> list[str]:
        tasks, _ = await service.list_tasks(db, limit=2)
        return [task.title for task in tasks]

    titles = run_db(settings, go)
    assert titles[0] == "live" and len(titles) == 2


def test_when_only_finished_tasks_exceed_the_cap_the_newest_are_kept(settings: Settings) -> None:
    for number in range(3):
        _status(settings, create(settings, title=f"old {number}"), TaskStatus.CANCELLED)

    async def go(db: AsyncSession) -> list[str]:
        tasks, _ = await service.list_tasks(db, limit=2)
        return [task.title for task in tasks]

    assert run_db(settings, go) == ["old 2", "old 1"]


def test_assign_judges_staleness_by_the_projects_threshold(settings: Settings) -> None:
    add_project(settings, "p-fast", "fast", stale_after_seconds=60)
    add_project(settings, "p-slow", "slow", stale_after_seconds=3600)
    # The server default (15 minutes) would get both wrong: five quiet
    # minutes are too many for the first project, thirty are fine for the
    # second.
    add_session(settings, "s-fast", project_id="p-fast", seen_ago=timedelta(minutes=5))
    add_session(settings, "s-slow", project_id="p-slow", seen_ago=timedelta(minutes=30))
    fast = create(settings, project_id="p-fast")
    slow = create(settings, project_id="p-slow")

    with pytest.raises(Conflict, match="stale"):
        assign(settings, fast, "s-fast")
    assign(settings, slow, "s-slow")

    assert task_row(settings, slow).status is TaskStatus.ASSIGNED


# --- the repository and the branches ----------------------------------------------

REPO = "github.com/example/demo"
OTHER_REPO = "github.com/example/tools"


def _branch(settings: Settings, task_id: str) -> tuple[str | None, str | None, str | None]:
    task = task_row(settings, task_id)
    return task.repo, task.base_branch, task.work_branch


def test_a_task_of_a_one_repo_project_gets_its_own_branch_off_main(settings: Settings) -> None:
    add_project(settings, repos=[REPO])

    task_id = create(settings, project_id="p1")

    assert _branch(settings, task_id) == (REPO, "main", f"beacon/{task_id}")


def test_the_base_branch_given_for_a_new_task_is_kept(settings: Settings) -> None:
    add_project(settings, repos=[REPO])

    task_id = create(settings, project_id="p1", repo=REPO, base_branch="release/1.2")

    assert _branch(settings, task_id) == (REPO, "release/1.2", f"beacon/{task_id}")


def test_a_project_with_several_repos_needs_the_repo_named(settings: Settings) -> None:
    add_project(settings, repos=[REPO, OTHER_REPO])

    with pytest.raises(Invalid, match="several repositories"):
        create(settings, project_id="p1")
    task_id = create(settings, project_id="p1", repo=OTHER_REPO)

    assert _branch(settings, task_id) == (OTHER_REPO, "main", f"beacon/{task_id}")


def test_a_repo_of_another_project_is_refused(settings: Settings) -> None:
    add_project(settings, repos=[REPO])
    add_project(settings, "p2", "tools", repos=[OTHER_REPO])

    with pytest.raises(Invalid, match="not a repository of the task's project"):
        create(settings, project_id="p1", repo=OTHER_REPO)

    assert fetch(settings, "SELECT 1 FROM tasks") == []


def test_the_repo_may_be_spelled_as_a_remote_url(settings: Settings) -> None:
    add_project(settings, repos=[REPO])

    task_id = create(settings, project_id="p1", repo="git@github.com:Example/Demo.git")

    assert task_row(settings, task_id).repo == REPO


@pytest.mark.parametrize(
    "branch",
    ["-main", "a..b", "two words", "main/", "main.lock", "$(reboot)", "main\nmain", "ma`in"],
    ids=["flag", "dots", "space", "trailing-slash", "lock", "subshell", "newline", "backtick"],
)
def test_an_invalid_base_branch_is_refused(settings: Settings, branch: str) -> None:
    add_project(settings, repos=[REPO])

    with pytest.raises(Invalid, match="base_branch"):
        create(settings, project_id="p1", base_branch=branch)


@pytest.mark.parametrize(
    "spec",
    [
        {"base_branch": "main"},
        {"repo": REPO},
        {"project_id": "p1", "base_branch": "main"},
        {"project_id": "p1", "repo": REPO},
    ],
    ids=["no-project-branch", "no-project-repo", "bare-project-branch", "bare-project-repo"],
)
def test_a_task_without_a_repository_takes_no_repo_or_base_branch(
    settings: Settings, spec: dict[str, str]
) -> None:
    add_project(settings)  # a project that owns no repository

    with pytest.raises(Invalid, match="no repository"):
        create(settings, **spec)


def test_a_task_without_a_repository_has_no_branch(settings: Settings) -> None:
    add_project(settings)

    assert _branch(settings, create(settings)) == (None, None, None)
    assert _branch(settings, create(settings, project_id="p1")) == (None, None, None)


def test_the_repo_and_base_branch_can_change_while_the_task_is_queued(settings: Settings) -> None:
    add_project(settings, repos=[REPO, OTHER_REPO])
    task_id = create(settings, project_id="p1", repo=REPO)

    _patch(settings, task_id, repo=OTHER_REPO, base_branch="develop")

    assert _branch(settings, task_id) == (OTHER_REPO, "develop", f"beacon/{task_id}")
    assert len(fetch(settings, "SELECT 1 FROM audit WHERE action = 'task.update'")) == 1


@pytest.mark.parametrize(
    "fields",
    [{"base_branch": "develop"}, {"repo": OTHER_REPO}, {"project_id": None}],
    ids=["base-branch", "repo", "project"],
)
def test_the_branch_cannot_change_once_the_task_left_the_queue(
    settings: Settings, fields: dict[str, Any]
) -> None:
    add_project(settings, repos=[REPO, OTHER_REPO])
    add_session(settings, project_id="p1")
    task_id = create(settings, project_id="p1", repo=REPO)
    assign(settings, task_id)

    with pytest.raises(Conflict, match="only while the task is queued"):
        _patch(settings, task_id, **fields)

    assert _branch(settings, task_id) == (REPO, "main", f"beacon/{task_id}")
    assert task_row(settings, task_id).project_id == "p1"


def test_a_held_task_still_takes_edits_that_leave_its_branch_alone(settings: Settings) -> None:
    add_project(settings, repos=[REPO])
    add_session(settings, project_id="p1")
    task_id = create(settings, project_id="p1")
    assign(settings, task_id)

    _patch(settings, task_id, title="Renamed", base_branch="main")  # the branch it has

    assert task_row(settings, task_id).title == "Renamed"


def test_an_edit_checks_the_branch_like_a_new_task(settings: Settings) -> None:
    add_project(settings, repos=[REPO])
    add_project(settings, "p2", "tools", repos=[OTHER_REPO])
    task_id = create(settings, project_id="p1")
    bare = create(settings)

    with pytest.raises(Invalid, match="base_branch"):
        _patch(settings, task_id, base_branch="a..b")
    with pytest.raises(Invalid, match="not a repository of the task's project"):
        _patch(settings, task_id, repo=OTHER_REPO)
    with pytest.raises(Invalid, match="no repository"):
        _patch(settings, bare, base_branch="main")


def test_clearing_the_base_branch_goes_back_to_main(settings: Settings) -> None:
    add_project(settings, repos=[REPO])
    task_id = create(settings, project_id="p1", base_branch="develop")

    _patch(settings, task_id, base_branch=None)

    assert _branch(settings, task_id) == (REPO, "main", f"beacon/{task_id}")


def test_moving_a_queued_task_to_another_project_settles_its_branch_again(
    settings: Settings,
) -> None:
    add_project(settings, repos=[REPO])
    add_project(settings, "p2", "tools", repos=[OTHER_REPO])
    task_id = create(settings, project_id="p1", base_branch="develop")

    _patch(settings, task_id, project_id="p2")
    moved = _branch(settings, task_id)
    _patch(settings, task_id, project_id=None)

    # The other project's repository, and its default base: `develop` was a
    # branch of the first one.
    assert moved == (OTHER_REPO, "main", f"beacon/{task_id}")
    assert _branch(settings, task_id) == (None, None, None)


def _pr_link_jobs(settings: Settings) -> list[Any]:
    rows = fetch(settings, "SELECT payload FROM jobs WHERE kind = 'github_pr_link'")
    return [row.payload for row in rows]


def _held_task_with_a_branch(settings: Settings) -> str:
    add_project(settings, repos=[REPO])
    add_session(settings, project_id="p1")
    task_id = create(settings, project_id="p1")
    assign(settings, task_id)
    return task_id


def _github_on(settings: Settings) -> Settings:
    # model_copy skips validation, so the App's id and key are not needed here.
    return settings.model_copy(update={"github_enabled": True})


def test_a_done_report_queues_the_pull_request_link_when_github_is_on(settings: Settings) -> None:
    github_on = _github_on(settings)
    task_id = _held_task_with_a_branch(github_on)

    _report(github_on, "done", "pushed the branch")

    assert _pr_link_jobs(settings) == [{"task_id": task_id}]


def test_a_done_report_queues_nothing_while_github_is_off(settings: Settings) -> None:
    _held_task_with_a_branch(settings)

    _report(settings, "done", "pushed the branch")

    assert _pr_link_jobs(settings) == []


def test_a_done_report_queues_nothing_for_a_task_without_a_branch(settings: Settings) -> None:
    github_on = _github_on(settings)
    add_session(github_on)
    assign(github_on, create(github_on))

    _report(github_on, "done", "nothing to push")

    assert _pr_link_jobs(settings) == []


@pytest.mark.parametrize("outcome", ["blocked", "failed"])
def test_only_a_done_report_queues_the_pull_request_link(settings: Settings, outcome: str) -> None:
    github_on = _github_on(settings)
    _held_task_with_a_branch(github_on)

    _report(github_on, outcome, "could not finish")

    assert _pr_link_jobs(settings) == []
