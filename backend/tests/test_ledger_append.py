"""The append core: gap-free seq, idempotency, routing, secrets, forced proposals."""

import asyncio
from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from beacon.auth.principals import OWNER
from beacon.config import Settings
from beacon.errors import Conflict, Forbidden, TooManyRequests, Unprocessable
from beacon.ledger import append, secrets
from beacon.ledger.schema import EntryIn, new_ulid
from beacon.models import Project
from tests.board_helpers import fetch, run_db
from tests.ledger_helpers import add, agent, entry, make_project


def test_200_concurrent_appends_get_seq_1_to_200(settings: Settings) -> None:
    pid = make_project(settings)
    principals = [agent(settings, pid, f"s{i}") for i in range(4)]

    async def run() -> list[int]:
        # Eight connections, 200 appends racing for the same counter row.
        engine = create_async_engine(settings.database_url, pool_size=8, max_overflow=0)
        factory = async_sessionmaker(engine, expire_on_commit=False)

        async def one(i: int) -> int:
            async with factory() as db:
                project = await db.get_one(Project, pid)
                result = await append.append_entry(
                    db,
                    principals[i % 4],
                    project,
                    entry(),
                    settings=settings.model_copy(update={"ledger_append_per_min": 1000}),
                )
                await db.commit()
                return result.entry.seq

        try:
            return list(await asyncio.gather(*(one(i) for i in range(200))))
        finally:
            await engine.dispose()

    seqs = asyncio.run(run())
    assert sorted(seqs) == list(range(1, 201))
    count, low, high = fetch(
        settings, "SELECT count(*), min(seq), max(seq) FROM ledger WHERE project_id = :p", p=pid
    )[0]
    assert (count, low, high) == (200, 1, 200)
    assert fetch(settings, "SELECT next_seq FROM ledger_counters")[0][0] == 201


def test_a_retried_id_returns_the_stored_entry(settings: Settings) -> None:
    pid = make_project(settings)
    session = agent(settings, pid)
    item = entry(summary="the cache key ignores the locale")
    first = add(settings, session, pid, item)
    again = add(settings, session, pid, item)
    assert (first.duplicate, again.duplicate) == (False, True)
    assert again.entry.seq == first.entry.seq == 1
    assert add(settings, session, pid).entry.seq == 2

    other = agent(settings, pid, "s2")
    with pytest.raises(Conflict, match="another source"):
        add(settings, other, pid, item)


def test_a_secret_is_refused_without_consuming_a_seq(settings: Settings) -> None:
    pid = make_project(settings)
    session = agent(settings, pid)
    with pytest.raises(Unprocessable, match="github-token"):
        add(settings, session, pid, summary="token is ghp_" + "a" * 36)
    assert fetch(settings, "SELECT count(*) FROM ledger")[0][0] == 0
    assert add(settings, session, pid).entry.seq == 1


def test_an_agent_can_only_propose(settings: Settings) -> None:
    pid = make_project(settings)
    session = agent(settings, pid)
    result = add(
        settings,
        session,
        pid,
        type="decision",
        subject="api/auth/token-ttl",
        status="accepted",
        summary="Cut the access-token TTL to 15 min",
        trust="human",  # ignored: provenance comes from the server
    )
    assert (result.entry.status, result.entry.trust) == ("proposed", "agent")
    assert result.entry.source == "beacon://machines/m1/sessions/s1"
    row = fetch(settings, "SELECT pending_seq, accepted_seq FROM ledger_current")[0]
    assert (row.pending_seq, row.accepted_seq) == (1, None)


def test_a_human_acceptance_and_a_retraction(settings: Settings) -> None:
    pid = make_project(settings)
    proposal = add(
        settings, agent(settings, pid), pid, type="decision", subject="db/pool", summary="pool 8"
    )
    accepted = add(
        settings,
        OWNER,
        pid,
        type="decision",
        subject="db/pool",
        status="accepted",
        summary="pool 8",
        supersedes=[proposal.entry.id],
    )
    assert accepted.entry.trust == "human"
    row = fetch(
        settings, "SELECT pending_seq, accepted_seq, accepted_entry_id FROM ledger_current"
    )[0]
    assert (row.pending_seq, row.accepted_seq, row.accepted_entry_id) == (
        None,
        2,
        accepted.entry.id,
    )

    async def retract(db: AsyncSession) -> append.Appended:
        return await append.append_as(
            db,
            OWNER,
            pid,
            {"type": "retraction", "summary": "wrong", "supersedes": [accepted.entry.id]},
        )

    run_db(settings, retract)
    assert fetch(settings, "SELECT accepted_seq FROM ledger_current")[0][0] is None
    assert fetch(settings, "SELECT entry_id FROM ledger_retracted")[0][0] == accepted.entry.id


def test_status_goes_to_the_ephemeral_table(settings: Settings) -> None:
    pid = make_project(settings)
    session = agent(settings, pid)
    add(settings, session, pid)
    status = add(settings, session, pid, type="status", summary="running the test suite")
    assert status.entry.seq == 2
    assert fetch(settings, "SELECT count(*) FROM ledger")[0][0] == 1
    row = fetch(settings, "SELECT seq, expires_at - recorded_at AS ttl FROM ephemeral")[0]
    assert row.seq == 2 and row.ttl.days == 7


def test_scope_archive_and_rate_limit(settings: Settings) -> None:
    pid = make_project(settings)
    other = make_project(settings, "other")
    with pytest.raises(Forbidden, match="own project"):
        add(settings, agent(settings, other, "s-other"), pid)
    with pytest.raises(Forbidden, match="no Beacon project"):
        add(settings, agent(settings, None, "s-none"), pid)

    limited = settings.model_copy(update={"ledger_append_per_min": 2})
    session = agent(settings, pid)
    add(limited, session, pid)
    add(limited, session, pid)
    with pytest.raises(TooManyRequests):
        add(limited, session, pid)

    async def archive(db: AsyncSession) -> None:
        project = await db.get_one(Project, pid)
        project.archived_at = datetime.now(UTC)

    run_db(settings, archive)
    with pytest.raises(Conflict, match="archived"):
        add(settings, session, pid)


def test_a_project_without_partitions_gets_them_on_first_append(settings: Settings) -> None:
    from tests.board_helpers import add_project

    add_project(settings, "p-old", "old")  # inserted directly, no listener ran
    assert add(settings, agent(settings, "p-old"), "p-old").entry.seq == 1


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"summary": "two\nlines"}, "one line"),
        ({"type": "decision", "summary": "x"}, "needs a subject"),
        ({"type": "answer", "summary": "x"}, "answers"),
        ({"summary": "x" * 201}, "200"),
        ({"type": "checkpoint", "summary": "x"}, "type"),
        ({"type": "finding", "summary": "x", "id": "not-a-ulid"}, "ULID"),
        ({"summary": "x", "body": [{"kind": "file", "uri": "javascript:alert(1)"}]}, "uri"),
        ({"summary": "x", "visibility": "public"}, "visibility"),
    ],
)
def test_the_schema_refuses(fields: dict[str, object], message: str) -> None:
    fields = {"id": new_ulid(), "type": "finding", **fields}
    with pytest.raises(ValidationError, match=message):
        EntryIn.model_validate(fields)


def test_the_schema_normalises() -> None:
    lower = new_ulid().lower()
    item = EntryIn.model_validate(
        {"id": lower, "type": "finding", "summary": "  padded  ", "status": "accepted"}
    )
    assert item.id == lower.upper() and item.summary == "padded" and item.status is None


@pytest.mark.parametrize(
    ("text", "rule"),
    [
        ("-----BEGIN OPENSSH PRIVATE KEY-----", "private-key"),
        ("ghp_" + "A1" * 18, "github-token"),
        ("github_pat_" + "a" * 30, "github-pat"),
        ("sk-ant-" + "x" * 30, "api-key-sk"),
        ("AKIAABCDEFGHIJKLMNOP", "aws-access-key"),
        ("eyJhbGciOiJIUzI1.eyJzdWIiOiIxMjM0.SflKxwRJSMeKKF2QT4", "jwt"),
        ("bm_" + "z" * 30, "beacon-token"),
        ("password=hunter22", "credential-assignment"),
        ('"api_key": "abcdef123"', "credential-assignment"),
        ("https://user:pa55word@example.com/repo", "url-credentials"),
        ("xoxb-1234567890-abcdef", "slack-token"),
        # Environment-variable style names: the keyword follows an underscore,
        # which is not a word boundary, so these used to slip through.
        ("DB_PASSWORD=hunter2hunter2", "credential-assignment"),
        ("export STRIPE_SECRET=abcdef123456", "credential-assignment"),
        ("AWS_SECRET_ACCESS_KEY=abcd1234efgh5678", "credential-assignment"),
        ("MY_API_KEY: abcdef123456", "credential-assignment"),
        ("GITHUB_ACCESS_TOKEN='abcdef123456'", "credential-assignment"),
        ("SECRET_KEY=abcdef123456", "credential-assignment"),
        ("dbPassword = hunter2hunter2", "credential-assignment"),
        ("Authorization: Basic dXNlcjpwYXNzd29yZA==", "authorization-basic"),
        ("curl -H 'Authorization: Bearer abcdefghijklmnopqrstuvwxyz'", "bearer-header"),
    ],
)
def test_secret_rules(text: str, rule: str) -> None:
    found = secrets.scan([f"before {text} after"])
    assert found is not None and found.name == rule


@pytest.mark.parametrize(
    "text",
    [
        "The token TTL is 15 minutes",
        "set password=<your password> in .env",
        "BEACON_SECRET_KEY=${SECRET}",
        "https://github.com/example/shop/pull/412",
        "sk-short",
        "password_min_length: 12",
        "SECRET_KEY=${SECRET_KEY}",
        "the password policy needs 12 characters",
        "pwd: ok",
        "Bearer auth is required",
        "Authorization: Basic auth is not used here",
        "max_tokens=100000",
    ],
)
def test_clean_text_passes(text: str) -> None:
    assert secrets.scan([text]) is None


TOKEN = "ghp_" + "a" * 36


@pytest.mark.parametrize(
    "fields",
    [
        {"summary": f"see {TOKEN}"},
        {"subject": f"keys/{TOKEN}"},
        {"model": TOKEN},
        {"body": [{"kind": "text", "text": f"the value is {TOKEN}"}]},
        {"body": [{"kind": "data", "data": {"nested": {"value": TOKEN}}}]},
        {"body": [{"kind": "file", "uri": f"https://example.com/{TOKEN}"}]},
        {"body": [{"kind": "file", "uri": "https://example.com/a", "mediaType": TOKEN}]},
        {"git": {"repo": f"https://example.com/{TOKEN}"}},
        {"git": {"branch": f"fix/{TOKEN}"}},
    ],
    ids=[
        "summary",
        "subject",
        "model",
        "text part",
        "data part",
        "file uri",
        "file mediaType",
        "git repo",
        "git branch",
    ],
)
def test_every_free_text_field_is_scanned(settings: Settings, fields: dict[str, Any]) -> None:
    pid = make_project(settings)
    session = agent(settings, pid)
    with pytest.raises(Unprocessable, match="github-token"):
        add(settings, session, pid, **fields)
    # Nothing was stored, and no seq was used up.
    assert fetch(settings, "SELECT count(*) FROM ledger")[0][0] == 0
    assert add(settings, session, pid).entry.seq == 1


@pytest.mark.parametrize(
    "fields",
    [
        {"body": [{"kind": "text", "text": "a\x00b"}]},
        {"body": [{"kind": "data", "data": {"k": "a\x00b"}}]},
        {"body": [{"kind": "data", "data": {"a\x00b": 1}}]},
        {"body": [{"kind": "data", "data": {"nested": [{"k": "a\x00b"}]}}]},
        {"model": "a\x00b"},
        {"git": {"branch": "a\x00b"}},
        {"git": {"repo": "a\x00b"}},
    ],
)
def test_a_nul_character_is_a_validation_error_not_a_database_error(
    fields: dict[str, Any],
) -> None:
    # Postgres refuses NUL in text and jsonb: without this, a 500.
    with pytest.raises(ValidationError, match="NUL"):
        entry(**fields)
