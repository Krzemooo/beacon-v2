"""Per-action policies (ADR-037) and the hard floor, held three times: the
API, the code and the database."""

import asyncio

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.ai import policy
from beacon.auth.principals import ORCHESTRATOR, Principal
from beacon.config import Settings
from beacon.db import create_engine, create_session_factory
from beacon.domain.actions import HARD_FLOOR, ActionName, Policy
from beacon.errors import Forbidden, Unprocessable
from tests.board_helpers import fetch, run_db

OWNER = Principal(kind="human", id="owner")


def test_list_shows_every_action_with_its_default(user_client: TestClient) -> None:
    rows = user_client.get("/api/settings/action-policies").json()
    assert [r["action"] for r in rows] == [a.value for a in ActionName]
    for row in rows:
        assert row["policy"] == "confirm"
        assert row["is_default"] is True
        assert row["hard_floor"] == (row["action"] in HARD_FLOOR)
        assert ("auto" in row["allowed"]) == (not row["hard_floor"])
        assert row["description"]


def test_needs_a_login(client: TestClient) -> None:
    assert client.get("/api/settings/action-policies").status_code == 401
    response = client.put("/api/settings/action-policies/ack_session", json={"policy": "auto"})
    assert response.status_code == 401


def test_change_a_policy_is_audited(user_client: TestClient, settings: Settings) -> None:
    response = user_client.put("/api/settings/action-policies/ack_session", json={"policy": "auto"})
    assert response.status_code == 200
    body = response.json()
    assert body["policy"] == "auto"
    assert body["is_default"] is False
    assert body["updated_by"]
    user_client.put("/api/settings/action-policies/ack_session", json={"policy": "deny"})
    rows = {r["action"]: r for r in user_client.get("/api/settings/action-policies").json()}
    assert rows["ack_session"]["policy"] == "deny"
    audit = fetch(
        settings,
        "SELECT actor_kind, target FROM audit WHERE action = 'policy.changed' ORDER BY id",
    )
    assert [(a.actor_kind, a.target) for a in audit] == [
        ("human", "ack_session"),
        ("human", "ack_session"),
    ]


@pytest.mark.parametrize("action", sorted(HARD_FLOOR))
def test_the_api_refuses_auto_on_the_hard_floor(
    user_client: TestClient, settings: Settings, action: ActionName
) -> None:
    response = user_client.put(f"/api/settings/action-policies/{action}", json={"policy": "auto"})
    assert response.status_code == 422
    assert "ADR-037" in response.json()["detail"]
    # confirm and deny are fine.
    for allowed in ("deny", "confirm"):
        response = user_client.put(
            f"/api/settings/action-policies/{action}", json={"policy": allowed}
        )
        assert response.status_code == 200
    assert fetch(settings, "SELECT policy FROM action_policies")[0].policy == "confirm"


def test_bad_input(user_client: TestClient) -> None:
    put = user_client.put
    assert put("/api/settings/action-policies/rm_rf", json={"policy": "auto"}).status_code == 422
    assert put(
        "/api/settings/action-policies/ack_session", json={"policy": "yolo"}
    ).status_code == (422)
    response = put("/api/settings/action-policies/ack_session", json={"policy": "auto", "x": 1})
    assert response.status_code == 422


def test_only_a_human_changes_a_policy(settings: Settings) -> None:
    async def go(db: AsyncSession) -> None:
        await policy.set_policy(db, ORCHESTRATOR, ActionName.ACK_SESSION, Policy.AUTO)

    with pytest.raises(Forbidden):
        run_db(settings, go)

    async def floor(db: AsyncSession) -> None:
        await policy.set_policy(db, OWNER, ActionName.START_SESSION, Policy.AUTO)

    with pytest.raises(Unprocessable):
        run_db(settings, floor)


def test_the_code_floors_a_row_forced_past_the_check(settings: Settings) -> None:
    """Even if the CHECK constraint were gone and a row said auto, the
    executor reads confirm."""

    async def go() -> Policy:
        engine = create_engine(settings.database_url)
        try:
            async with create_session_factory(engine)() as db:
                # Inside one transaction that is rolled back: the constraint
                # comes back untouched.
                await db.execute(
                    text(
                        "ALTER TABLE action_policies DROP CONSTRAINT ck_action_policies_hard_floor"
                    )
                )
                await db.execute(
                    text(
                        "INSERT INTO action_policies (action, policy, updated_at, updated_by) "
                        "VALUES ('start_session', 'auto', now(), 'sql')"
                    )
                )
                found = await policy.effective_policy(db, ActionName.START_SESSION)
                await db.rollback()
                return found
        finally:
            await engine.dispose()

    assert asyncio.run(go()) is Policy.CONFIRM
    assert policy.floor(ActionName.SEND_TO_SESSION, Policy.AUTO) is Policy.CONFIRM
    assert policy.floor(ActionName.ACK_SESSION, Policy.AUTO) is Policy.AUTO


@pytest.mark.parametrize("action", sorted(HARD_FLOOR))
def test_the_database_refuses_auto_on_the_hard_floor(settings: Settings, action: str) -> None:
    async def go(db: AsyncSession) -> None:
        await db.execute(
            text(
                "INSERT INTO action_policies (action, policy, updated_at, updated_by) "
                "VALUES (:a, 'auto', now(), 'sql')"
            ),
            {"a": action},
        )

    with pytest.raises(IntegrityError, match="ck_action_policies_hard_floor"):
        run_db(settings, go)
