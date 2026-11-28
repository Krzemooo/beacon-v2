"""Sessions "started by Beacon": a join on the session id the agent chose, and only
for hooks from the machine the action went to (PLAN-009 step 6)."""

import asyncio
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from beacon.config import Settings
from beacon.db import create_engine, create_session_factory
from beacon.models import AgentAction, Machine
from tests.conftest import post_event

SESSION = "3f0c2a8e-5b7d-4c1e-9a6f-0d1e2f3a4b5c"


async def _seed(settings: Settings, machine_name: str) -> None:
    engine = create_engine(settings.database_url)
    try:
        async with create_session_factory(engine)() as db:
            now = datetime.now(UTC)
            db.add(
                Machine(
                    machine_id="m1",
                    name=machine_name,
                    token_hash="x",
                    enrolled_at=now,
                    agent_enabled=True,
                )
            )
            await db.flush()
            db.add(
                AgentAction(
                    action_id="9b1e4c2d-7a3f-4e8b-8c9d-0e1f2a3b4c5d",
                    machine_id="m1",
                    kind="start_session",
                    params={"mode": "headless", "cwd": "/w", "prompt": "x"},
                    params_digest="d",
                    session_id=SESSION,
                    actor_kind="human",
                    actor_id="owner",
                    state="succeeded",
                    created_at=now,
                    expires_at=now + timedelta(seconds=60),
                    result={"session_id": SESSION, "mode": "headless", "pid": 1},
                )
            )
            await db.commit()
    finally:
        await engine.dispose()


def test_a_session_from_the_agents_machine_is_started_by_beacon(
    user_client: TestClient, settings: Settings
) -> None:
    asyncio.run(_seed(settings, "studio"))
    post_event(user_client, machine="studio", session_id=SESSION, hook_event_name="SessionStart")
    post_event(user_client, machine="studio", session_id="human-session")
    sessions = {s["session_id"]: s for s in user_client.get("/api/sessions").json()}
    assert sessions[SESSION]["started_by_beacon"] is True
    assert sessions["human-session"]["started_by_beacon"] is False
    detail = user_client.get(f"/api/sessions/{SESSION}").json()
    assert detail["started_by_beacon"] is True


def test_the_same_id_from_another_machine_is_not_linked(
    user_client: TestClient, settings: Settings
) -> None:
    asyncio.run(_seed(settings, "studio"))
    post_event(user_client, machine="laptop", session_id=SESSION)
    session = user_client.get(f"/api/sessions/{SESSION}").json()
    assert session["machine"] == "laptop" and session["started_by_beacon"] is False
