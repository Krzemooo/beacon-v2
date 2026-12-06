"""Shared test fixtures.

Tests run against a real Postgres with pgvector in a throwaway container
(testcontainers), not SQLite and not mocks: the production database is
Postgres, and differences between databases are exactly the bugs a fake hides.
"""

import asyncio
import time
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection
from testcontainers.community.postgres import PostgresContainer

from beacon.ai import client as ai_client
from beacon.auth.passwords import hash_password
from beacon.config import Settings
from beacon.db import Base, create_engine
from beacon.ingest.hmac_tokens import mint_token
from beacon.main import create_app
from tests.fakes.openai_server import FakeOpenAI

BACKEND_DIR = Path(__file__).resolve().parents[1]
PGVECTOR_IMAGE = "pgvector/pgvector:pg17"

INGEST_SECRET = "test-ingest-secret"
PASSWORD = "correct horse battery staple"


@pytest.fixture(scope="session")
def database_url() -> Iterator[str]:
    """One container for the whole test run, migrated to head."""
    with PostgresContainer(PGVECTOR_IMAGE, driver="asyncpg") as pg:
        url = pg.get_connection_url()
        run_migrations(url, "head")
        yield url


def run_migrations(url: str, target: str, *, downgrade: bool = False) -> None:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", url)
    # Keep pytest's log capture: alembic.ini's logging config would replace it.
    cfg.attributes["configure_logger"] = False
    if downgrade:
        command.downgrade(cfg, target)
    else:
        command.upgrade(cfg, target)


@pytest.fixture(scope="session")
def password_hash() -> str:
    # Session-scoped: scrypt is slow on purpose, so hash once per run.
    return hash_password(PASSWORD)


@pytest.fixture
def settings(database_url: str, password_hash: str) -> Iterator[Settings]:
    _default_repo.start(database_url)
    yield Settings(
        database_url=database_url,
        ingest_secret=SecretStr(INGEST_SECRET),
        panel_password_hash=SecretStr(password_hash),
        secret_key=SecretStr("test-secret-key"),
    )
    _default_repo.stop()
    # Every test starts from empty tables.
    asyncio.run(_truncate(database_url))


async def _truncate(url: str) -> None:
    engine = create_engine(url)
    try:
        async with engine.begin() as conn:
            # Per-project ledger partitions are tables: TRUNCATE would empty
            # them but leave them behind, and hundreds of leftover partitions
            # slow every later query's planning. Drop them.
            await drop_project_partitions(conn)
            # Every table the models define, so a new table cannot leak state
            # from one test into the next just because nobody listed it here.
            tables = ", ".join(table.name for table in Base.metadata.sorted_tables)
            await conn.execute(text(f"TRUNCATE {tables}"))
    finally:
        await engine.dispose()


async def drop_project_partitions(conn: AsyncConnection) -> None:
    names = await conn.scalars(
        text(
            "SELECT c.relname FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid "
            "WHERE i.inhparent IN ('ledger'::regclass, 'ledger_current'::regclass)"
        )
    )
    for name in list(names):
        # The names come from pg_class and match ledger(_current)_p_<n>.
        await conn.exec_driver_sql(f'DROP TABLE "{name}"')


AI_BASE_URL = "http://llm.test/v1"


@pytest.fixture
def fake_ai(monkeypatch: pytest.MonkeyPatch) -> FakeOpenAI:
    """The fake model server, wired in place of real HTTP for every AI client
    built during the test. Never a real model."""
    fake = FakeOpenAI()
    monkeypatch.setattr(ai_client, "transport", fake.transport())
    return fake


@pytest.fixture
def ai_settings(settings: Settings, fake_ai: FakeOpenAI) -> Settings:
    """``settings`` with AI configured against the fake server."""
    return settings.model_copy(
        update={
            "ai_base_url": AI_BASE_URL,
            "ai_api_key": SecretStr("sk-test-secret-key"),
            "ai_model": "test-orchestrator",
            "ai_models": "test-orchestrator,test-strong",
            "ai_fast_model": "test-fast",
            "ai_embed_model": "test-embed",
        }
    )


@pytest.fixture
def ai_client_app(ai_settings: Settings) -> Iterator[TestClient]:
    """A logged-in client of an app with AI configured."""
    with TestClient(create_app(ai_settings)) as c:
        response = c.post("/api/auth/login", json={"password": PASSWORD})
        assert response.status_code == 204
        yield c


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    # Using TestClient as a context manager runs the app's lifespan, so the
    # engine is created and disposed exactly as in production.
    with TestClient(create_app(settings)) as c:
        yield c


@pytest.fixture
def user_client(client: TestClient) -> TestClient:
    """A client that is logged in to the panel."""
    response = client.post("/api/auth/login", json={"password": PASSWORD})
    assert response.status_code == 204
    return client


# Beacon keeps only the sessions that belong to a project, so the events the
# tests post must come from a repository a project owns. ``make_event`` sends
# DEFAULT_REMOTE unless told otherwise, and the first time a test builds such an
# event the project that owns it is created (see ``_DefaultRepo``). Pass
# ``git_remote=`` (another repository, or None for none) to choose differently.
DEFAULT_REMOTE = "github.com/example/default"


class _DefaultRepo:
    """The project that owns DEFAULT_REMOTE in the current test's database.

    Created lazily, by plain SQL: through the API it would also add audit rows,
    a ledger partition and a ``projects`` entry to every test that posts one
    event, and most of them never look at projects.
    """

    def __init__(self) -> None:
        self._database_url: str | None = None
        self._ready = False

    def start(self, database_url: str) -> None:
        self._database_url = database_url
        self._ready = False

    def stop(self) -> None:
        self._database_url = None

    def ensure(self) -> None:
        # No database (a test of pure code): nothing to create.
        if self._ready or self._database_url is None:
            return
        url = self._database_url

        async def create() -> None:
            engine = create_engine(url)
            try:
                async with engine.begin() as conn:
                    await conn.execute(
                        text(
                            "INSERT INTO projects (project_id, slug, name, created_at) "
                            "VALUES ('p-default', 'default-project', 'Default project', now())"
                        )
                    )
                    await conn.execute(
                        text(
                            "INSERT INTO project_repos (remote_url_normalized, project_id, "
                            "added_at) VALUES (:remote, 'p-default', now())"
                        ),
                        {"remote": DEFAULT_REMOTE},
                    )
            finally:
                await engine.dispose()

        # A worker thread, because make_event is also called inside running
        # event loops, where asyncio.run cannot nest; .result() re-raises its errors.
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(asyncio.run, create()).result()
        self._ready = True


_default_repo = _DefaultRepo()


def make_event(**overrides: Any) -> dict[str, Any]:
    """A valid POST /events body, as the v1 reporter builds it. Its session
    belongs to the default project (see DEFAULT_REMOTE)."""
    event: dict[str, Any] = {
        "event_id": str(uuid.uuid4()),
        "machine": "mac-mini",
        "tool": "claude-code",
        "session_id": "session-1",
        "project": "beacon",
        "cwd": "/home/dev/beacon",
        "git_remote": DEFAULT_REMOTE,
        "hook_event_name": "UserPromptSubmit",
        "status": "working",
        "message": "fix the tests",
        "permission_mode": "default",
        "timestamp": datetime.now(UTC).isoformat(),
    }
    event.update(overrides)
    if event["git_remote"] == DEFAULT_REMOTE:
        _default_repo.ensure()
    return event


def auth_for(event: dict[str, Any], secret: str = INGEST_SECRET) -> dict[str, str]:
    token = mint_token(event["machine"], event["session_id"], int(time.time()) + 300, secret)
    return {"Authorization": f"Bearer {token}"}


def post_event(client: TestClient, **overrides: Any) -> dict[str, Any]:
    event = make_event(**overrides)
    response = client.post("/events", json=event, headers=auth_for(event))
    assert response.status_code == 204, response.text
    return event


def unlink_session(settings: Settings, session_id: str = "session-1") -> None:
    """Take an existing session out of its project, as if its repo had been
    removed from the project. (Ingest never creates such a session, so a test
    that needs one makes it this way.)"""

    async def go() -> None:
        engine = create_engine(settings.database_url)
        try:
            async with engine.begin() as conn:
                await conn.execute(
                    text("UPDATE sessions SET project_id = NULL WHERE session_id = :id"),
                    {"id": session_id},
                )
        finally:
            await engine.dispose()

    asyncio.run(go())


@contextmanager
def live_stream(client: TestClient) -> Iterator[Callable[[], dict[str, Any]]]:
    """Watch what the app sends to open panels; yields ``next_message()``.

    A change reaches the hub the long way round: ``pg_notify`` in the request's
    transaction, then Postgres delivers it to the app's LISTEN connection after
    the commit. So the message arrives *after* the request returns, and one
    sent before the connection is up is lost (delivery is at most once).
    Hence both waits: for the listener first, then for the message.
    """
    state = client.app.state  # type: ignore[attr-defined]
    deadline = time.monotonic() + 5
    while not state.listener.connected.is_set():
        assert time.monotonic() < deadline, "the app never started listening"
        time.sleep(0.01)

    with state.hub.subscribe() as queue:

        def next_message() -> dict[str, Any]:
            # Nobody awaits the queue, so polling it from this thread is safe.
            give_up = time.monotonic() + 5
            while True:
                try:
                    message: dict[str, Any] = queue.get_nowait()
                    return message
                except asyncio.QueueEmpty:
                    assert time.monotonic() < give_up, "no live message arrived"
                    time.sleep(0.01)

        yield next_message


def enroll_machine(client: TestClient, name: str = "mac-mini", audience: str = "cloud") -> str:
    """Enroll a machine through the panel (``client`` must be logged in);
    returns its ``bm_`` token. ``audience`` is the ledger audience it is
    enrolled for: ``lan`` for a machine that runs a model on your own network."""
    token = client.post("/api/enrollments", json={"audience": audience}).json()["token"]
    response = client.post("/enroll", json={"token": token, "machine": name, "tool": "claude-code"})
    assert response.status_code == 200, response.text
    machine_token: str = response.json()["token"]
    return machine_token
