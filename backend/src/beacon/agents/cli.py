"""``beacon-agent-dispatch``: send one action to a machine's agent by hand.

For the operator, inside the container (it reads the same settings as the
app), to check an agent before the chat's actions use it:

    docker compose exec app beacon-agent-dispatch studio list_sessions
    docker compose exec app beacon-agent-dispatch studio start_session \\
        '{"mode": "headless", "cwd": "/home/me/src/app", "prompt": "Run the tests"}'

Audited as ``human``/``cli``: whoever can run commands in the container is
the operator. Prints the action's row as JSON once it is final (or after
``--wait`` seconds); exits 0 when it succeeded, 1 when it did not, 2 when
Beacon refused to send it.
"""

import argparse
import asyncio
import json
import sys
from typing import Any

from sqlalchemy import or_, select

from beacon.agents import dispatch
from beacon.auth.principals import Principal
from beacon.config import get_settings
from beacon.db import create_engine, create_session_factory
from beacon.domain.agents import AgentActionKind
from beacon.errors import DomainError
from beacon.models import AgentAction, Machine

CLI = Principal(kind="human", id="cli")


def _row(row: AgentAction) -> dict[str, Any]:
    return {
        "action_id": row.action_id,
        "kind": row.kind,
        "state": row.state,
        "session_id": row.session_id,
        "result": row.result,
        "error_code": row.error_code,
        "error_message": row.error_message,
    }


async def run(machine: str, kind: AgentActionKind, params: dict[str, Any], wait: float) -> int:
    settings = get_settings()
    engine = create_engine(settings.database_url)
    sessions = create_session_factory(engine)
    try:
        async with sessions() as db:
            machine_id = await db.scalar(
                select(Machine.machine_id).where(
                    or_(Machine.machine_id == machine, Machine.name == machine),
                    Machine.revoked_at.is_(None),
                )
            )
            if machine_id is None:
                print(f"no live machine {machine!r}", file=sys.stderr)
                return 2
            try:
                row = await dispatch.dispatch(
                    db, machine_id, kind, params, actor=CLI, settings=settings
                )
            except DomainError as exc:
                print(f"refused: {exc.message}", file=sys.stderr)
                return 2
            await db.commit()
            action_id = row.action_id
        final = await dispatch.wait_result(sessions, action_id, wait)
        print(json.dumps(_row(final), indent=2, default=str))
        return 0 if final.state == "succeeded" else 1
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="beacon-agent-dispatch", description=__doc__)
    parser.add_argument("machine", help="machine name or id")
    parser.add_argument("kind", choices=[kind.value for kind in AgentActionKind])
    parser.add_argument("params", nargs="?", default="{}", help="JSON object")
    parser.add_argument("--wait", type=float, default=30.0, help="seconds to wait for a result")
    args = parser.parse_args(argv)
    try:
        params = json.loads(args.params)
    except ValueError:
        parser.error("params must be a JSON object")
    if not isinstance(params, dict):
        parser.error("params must be a JSON object")
    sys.exit(asyncio.run(run(args.machine, AgentActionKind(args.kind), params, args.wait)))
