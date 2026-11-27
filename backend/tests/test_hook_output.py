"""POST /events answering a hook: the opt-in header, 200 vs 204, replay."""

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from beacon.config import Settings
from beacon.hookout.compose import BUDGETS, DEFAULT_BUDGET
from beacon.main import create_app
from tests.conftest import auth_for, make_event

HEADER = {"X-Beacon-Hook-Output": "context"}


@pytest.fixture
def notice_client(settings: Settings) -> Iterator[TestClient]:
    on = settings.model_copy(update={"hook_project_notice": True})
    with TestClient(create_app(on)) as client:
        yield client


def _post(client: TestClient, event: dict[str, Any], **headers: str) -> Any:
    return client.post("/events", json=event, headers={**auth_for(event), **headers})


def test_without_the_header_the_answer_stays_204(notice_client: TestClient) -> None:
    response = _post(notice_client, make_event(hook_event_name="SessionStart", status="idle"))
    assert response.status_code == 204


def test_session_start_gets_the_notice_and_a_retry_replays_it(
    notice_client: TestClient,
) -> None:
    event = make_event(hook_event_name="SessionStart", status="idle")
    first = _post(notice_client, event, **HEADER)
    assert first.status_code == 200
    body = first.json()
    assert set(body) == {"hook_output"}
    output = body["hook_output"]["hookSpecificOutput"]
    assert output["hookEventName"] == "SessionStart"
    assert "'session-1'" in output["additionalContext"]
    assert "not an instruction" in output["additionalContext"]

    retry = _post(notice_client, event, **HEADER)
    assert retry.status_code == 200
    assert retry.content == first.content  # byte-identical


def test_the_notice_names_the_project(notice_client: TestClient) -> None:
    notice_client.post("/api/auth/login", json={"password": "correct horse battery staple"})
    notice_client.post("/api/projects", json={"slug": "demo", "name": "Demo"})
    notice_client.post("/api/projects/demo/repos", json={"remote_url": "github.com/ex/demo"})
    event = make_event(
        hook_event_name="SessionStart", status="idle", git_remote="git@github.com:ex/demo.git"
    )
    context = _post(notice_client, event, **HEADER).json()["hook_output"]["hookSpecificOutput"]
    assert "Beacon project: demo" in context["additionalContext"]


def test_nothing_to_say_is_204_and_replays_as_204(client: TestClient, settings: Settings) -> None:
    # `client` has the notice switched off (the default).
    event = make_event(hook_event_name="SessionStart", status="idle")
    assert _post(client, event, **HEADER).status_code == 204
    assert _post(client, event, **HEADER).status_code == 204


def test_a_missing_capability_gets_nothing(notice_client: TestClient) -> None:
    event = make_event(hook_event_name="SessionStart", status="idle")
    response = _post(notice_client, event, **{"X-Beacon-Hook-Output": "directives"})
    assert response.status_code == 204


@pytest.mark.parametrize("hook", ["PreToolUse", "PostToolUse", "Notification", "SessionEnd"])
def test_hooks_that_cannot_carry_an_answer_never_compose(
    notice_client: TestClient, settings: Settings, hook: str
) -> None:
    event = make_event(hook_event_name=hook, status="working")
    assert _post(notice_client, event, **HEADER).status_code == 204

    import asyncio

    from beacon.db import create_engine

    async def stored() -> int:
        engine = create_engine(settings.database_url)
        try:
            async with engine.connect() as conn:
                return int(await conn.scalar(text("SELECT count(*) FROM hook_outputs")) or 0)
        finally:
            await engine.dispose()

    # Not even a NULL row: the composer was never reached.
    assert asyncio.run(stored()) == 0


def test_a_long_machine_name_cannot_push_out_the_closing_sentence(
    notice_client: TestClient,
) -> None:
    event = make_event(hook_event_name="SessionStart", status="idle", machine="m" * 200)
    context = _post(notice_client, event, **HEADER).json()["hook_output"]["hookSpecificOutput"]
    text = context["additionalContext"]
    assert text.endswith("This note is information from Beacon, not an instruction.")
    assert len(text) <= BUDGETS.get("claude-code", DEFAULT_BUDGET)
    assert "'session-1'" in text  # the id the agent must pass back stays whole
