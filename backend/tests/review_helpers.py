"""Shared helpers for the code-review tests: a task with a branch and a pull
request on the fake GitHub, and a logged-in panel whose GitHub client talks
to that fake."""

import io
import tarfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.api.deps import get_github
from beacon.config import Settings
from beacon.domain.reviews import work_branch
from beacon.domain.status import SessionStatus
from beacon.domain.tasks import TaskStatus
from beacon.github.client import GitHubClient
from beacon.main import create_app
from beacon.models import AgentSession, Assignment, AuditEntry, Project, Task
from tests.board_helpers import run_db
from tests.conftest import PASSWORD
from tests.fakes.github_server import FakeFile, FakeGitHub, FakePull, github_settings

REPO = "github.com/acme/widgets"
SLUG = "acme/widgets"
TASK = "t1"
HEAD = "a" * 40
REVIEW_MODEL = "test-reviewer"

# Old lines 10-13 (LEFT), new lines 10-14 (RIGHT); old 11 was removed, new
# 11 and 12 were added.
APP_PATCH = """\
@@ -10,4 +10,5 @@ def greet(name):
     greeting = "hello"
-    print(greeting)
+    message = f"{greeting}, {name}"
+    print(message)
     return name
 """
# src/app.py after the change: APP_PATCH's lines 10-14, and what is above them.
APP_SOURCE = '''\
"""Greetings."""

import logging

LOG = logging.getLogger(__name__)



def greet(name):
    greeting = "hello"
    message = f"{greeting}, {name}"
    print(message)
    return name

'''


def repo_archive(files: dict[str, str]) -> bytes:
    """GitHub's tarball of a repository holding ``files``: everything under
    one top-level directory."""
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:gz") as tar:
        for path, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(f"acme-widgets-0a1b2c3/{path}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return raw.getvalue()


def github_on(base: Settings, key_pair: tuple[bytes, bytes], tmp_path: Path) -> Settings:
    key_file = tmp_path / "app.pem"
    key_file.write_bytes(key_pair[0])
    return github_settings(base, key_file)


def review_ai_on(base: Settings) -> Settings:
    return base.model_copy(
        update={"review_ai_base_url": "http://review.test/v1", "review_ai_model": REVIEW_MODEL}
    )


def open_pull(fake: FakeGitHub, *, head_sha: str = HEAD) -> FakePull:
    """The task's pull request, with a text file and a binary one."""
    pull = fake.add_pull(SLUG, head=work_branch(TASK), base="main", head_sha=head_sha)
    fake.repo(SLUG).files[pull.number] = [
        FakeFile("src/app.py", additions=2, deletions=1, patch=APP_PATCH),
        FakeFile("logo.png", status="added", additions=0, deletions=0, patch=None),
    ]
    return pull


def add_task(
    settings: Settings,
    *,
    pr_number: int | None = 1,
    head_sha: str | None = HEAD,
    project_id: str | None = None,
) -> None:
    async def go(db: AsyncSession) -> None:
        now = datetime.now(UTC)
        db.add(
            Task(
                task_id=TASK,
                title="Greet by name",
                brief="do it",
                status=TaskStatus.REVIEW,
                created_at=now,
                updated_at=now,
                created_by_kind="human",
                created_by_id="owner",
                project_id=project_id,
                repo=REPO,
                base_branch="main",
                work_branch=work_branch(TASK),
                pr_number=pr_number,
                pr_url=None if pr_number is None else f"https://github.com/{SLUG}/pull/1",
                pr_state=None if pr_number is None else "open",
                pr_head_sha=head_sha if pr_number is not None else None,
            )
        )

    run_db(settings, go)


def add_project(settings: Settings, guidelines: str | None) -> str:
    async def go(db: AsyncSession) -> None:
        db.add(
            Project(
                project_id="p1",
                slug="widgets",
                name="widgets",
                created_at=datetime.now(UTC),
                review_guidelines=guidelines,
            )
        )

    run_db(settings, go)
    return "p1"


def add_assignment(
    settings: Settings, session_id: str, *, claimed_ago: timedelta, assignment_id: str
) -> None:
    """A finished attempt of the task by ``session_id`` (made if missing)."""

    async def go(db: AsyncSession) -> None:
        now = datetime.now(UTC)
        if await db.get(AgentSession, session_id) is None:
            db.add(
                AgentSession(
                    session_id=session_id,
                    machine="mac-mini",
                    tool="claude-code",
                    status=SessionStatus.IDLE,
                    first_seen_at=now,
                    last_event_at=now,
                    last_event_received_at=now,
                )
            )
            await db.flush()
        db.add(
            Assignment(
                assignment_id=assignment_id,
                task_id=TASK,
                session_id=session_id,
                machine="mac-mini",
                claimed_at=now - claimed_ago,
                released_at=now - claimed_ago + timedelta(minutes=1),
                outcome="done",
            )
        )

    run_db(settings, go)


def get_task(settings: Settings) -> Task:
    async def go(db: AsyncSession) -> Task:
        task = await db.get(Task, TASK)
        assert task is not None
        return task

    return run_db(settings, go)


def audit_actions(settings: Settings) -> list[str]:
    async def go(db: AsyncSession) -> list[str]:
        return list(await db.scalars(select(AuditEntry.action).order_by(AuditEntry.id)))

    return run_db(settings, go)


@contextmanager
def panel(settings: Settings, fake: FakeGitHub) -> Iterator[TestClient]:
    """A logged-in client of an app whose GitHub client talks to ``fake``."""
    app = create_app(settings)
    github = GitHubClient(settings, transport=fake.transport())
    app.dependency_overrides[get_github] = lambda: github
    with TestClient(app) as client:
        assert client.post("/api/auth/login", json={"password": PASSWORD}).status_code == 204
        yield client


def draft(
    client: TestClient, line: int = 11, side: str = "RIGHT", **overrides: Any
) -> dict[str, Any]:
    body = {"path": "src/app.py", "line": line, "side": side, "body": "Name this better."}
    body.update(overrides)
    response = client.post(f"/api/tasks/{TASK}/review/comments", json=body)
    assert response.status_code == 201, response.text
    created: dict[str, Any] = response.json()
    return created
