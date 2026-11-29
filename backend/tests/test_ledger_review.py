"""The review queue (accept, reject, retract) and quarantine."""

from typing import Any

from fastapi.testclient import TestClient

from beacon.config import Settings
from beacon.ledger.review import LedgerAction
from tests.board_helpers import fetch
from tests.conftest import post_event
from tests.ledger_helpers import REMOTE, body, login, logout, s_headers, world

URL = "/api/projects/demo/ledger/entries"


def _propose(client: TestClient, token: str, **fields: Any) -> dict[str, Any]:
    fields.setdefault("type", "decision")
    fields.setdefault("subject", "api/auth/token-ttl")
    fields.setdefault("status", "accepted")  # stored as proposed anyway
    fields.setdefault("summary", "Cut the access-token TTL to 15 minutes")
    response = client.post(URL, json=body(**fields), headers=s_headers(token))
    assert response.status_code == 201, response.text
    entry: dict[str, Any] = response.json()
    return entry


def test_only_the_human_accepts(client: TestClient, settings: Settings) -> None:
    token = world(client)
    proposal = _propose(client, token)
    assert proposal["status"] == "proposed"
    accept_url = f"{URL}/{proposal['id']}/accept"
    assert client.post(accept_url, json={}, headers=s_headers(token)).status_code == 401

    login(client)
    queue = client.get("/api/ledger/review").json()
    assert [(i["project"], i["proposal"]["id"]) for i in queue] == [("demo", proposal["id"])]

    accepted = client.post(accept_url, json={"reason": "agreed in standup"})
    assert accepted.status_code == 200, accepted.text
    out = accepted.json()
    assert (out["status"], out["provenance"]["trust"], out["supersedes"]) == (
        "accepted",
        "human",
        [proposal["id"]],
    )
    assert client.get("/api/ledger/review").json() == []
    row = fetch(
        settings, "SELECT accepted_seq, accepted_entry_id, pending_seq FROM ledger_current"
    )[0]
    assert (row.accepted_seq, row.accepted_entry_id, row.pending_seq) == (2, out["id"], None)
    actions = {(r["action"], r["actor_kind"]) for r in client.get("/api/audit").json()}
    assert (str(LedgerAction.ACCEPT), "human") in actions
    # An accepted copy is not a proposal, so it cannot be accepted again.
    # (A second verdict on the proposal itself: test_ledger_decided_once.py.)
    assert client.post(f"{URL}/{out['id']}/accept", json={}).status_code == 409
    logout(client)

    # The next digest lists it as a current decision.
    digest = client.get("/api/ledger/digest", headers=s_headers(token)).text
    current = digest.split("Current decisions and conventions")[1]
    assert "decision/accepted · trust=human · panel] api/auth/token-ttl" in current


def test_reject_clears_the_pending_slot(client: TestClient, settings: Settings) -> None:
    token = world(client)
    proposal = _propose(client, token)
    login(client)
    rejected = client.post(f"{URL}/{proposal['id']}/reject", json={"reason": "too short"})
    assert rejected.status_code == 200 and rejected.json()["status"] == "rejected"
    assert fetch(settings, "SELECT pending_seq, accepted_seq FROM ledger_current")[0] == (
        None,
        None,
    )
    assert client.get("/api/ledger/review").json() == []


def test_retraction_rules(client: TestClient, settings: Settings) -> None:
    token = world(client)
    post_event(client, session_id="s-2", git_remote=REMOTE)
    mine = client.post(URL, json=body(summary="wrong finding"), headers=s_headers(token)).json()
    theirs = client.post(URL, json=body(), headers=s_headers(token, "s-2")).json()
    decision = _propose(client, token)

    def retract(entry: dict[str, Any], session: str = "s-1", **extra: Any) -> Any:
        return client.post(
            f"{URL}/{entry['id']}/retract", json=extra, headers=s_headers(token, session)
        )

    assert retract(theirs).status_code == 403  # not its own
    assert retract(decision).status_code == 403  # decisions: humans only
    leaked = retract(mine, reason="key was sk-" + "q" * 30)
    assert leaked.status_code == 422
    done = retract(mine, reason="misread the log")
    assert done.status_code == 200, done.text
    assert done.json()["type"] == "retraction"
    assert done.json()["summary"] == f"Retracted #{mine['seq']}: misread the log"
    assert retract(mine).status_code == 409

    tail = client.get(URL, headers=s_headers(token)).json()
    assert mine["id"] not in {e["id"] for e in tail}  # hidden from agents

    login(client)
    flagged = {e["id"]: e for e in client.get(URL).json()}
    assert flagged[mine["id"]]["retracted"] is True  # the panel still sees it
    assert client.post(f"{URL}/{decision['id']}/retract", json={}).status_code == 200
    assert fetch(settings, "SELECT pending_seq FROM ledger_current")[0][0] is None


def test_quarantine_hides_without_deleting(client: TestClient, settings: Settings) -> None:
    token = world(client)
    post_event(client, session_id="s-2", git_remote=REMOTE)
    bad = client.post(URL, json=body(summary="poisoned note"), headers=s_headers(token)).json()
    client.post(URL, json=body(summary="from another session"), headers=s_headers(token, "s-2"))

    login(client)
    created = client.post(
        "/api/ledger/quarantine",
        json={"project": "demo", "source_kind": "session", "source_id": "s-1", "reason": "odd"},
    )
    assert created.status_code == 201, created.text
    again = client.post(
        "/api/ledger/quarantine",
        json={"project": "demo", "source_kind": "session", "source_id": "s-1"},
    )
    assert again.status_code == 409
    panel = {e["summary"]: e for e in client.get(URL).json()}
    assert panel["poisoned note"]["quarantined"] is True
    logout(client)

    seen = [e["summary"] for e in client.get(URL, headers=s_headers(token, "s-2")).json()]
    assert seen == ["from another session"]
    assert "poisoned" not in client.get("/api/ledger/digest", headers=s_headers(token, "s-2")).text
    assert client.get(f"{URL}/{bad['id']}", headers=s_headers(token, "s-2")).status_code == 404
    assert fetch(settings, "SELECT count(*) FROM ledger")[0][0] == 2  # nothing deleted

    login(client)
    qid = created.json()["quarantine_id"]
    assert client.delete(f"/api/ledger/quarantine/{qid}").status_code == 200
    assert client.get("/api/ledger/quarantine").json() == []
    logout(client)
    seen = [e["summary"] for e in client.get(URL, headers=s_headers(token, "s-2")).json()]
    assert "poisoned note" in seen


def test_machine_quarantine_across_projects(client: TestClient, settings: Settings) -> None:
    token = world(client)
    client.post(URL, json=body(summary="from the machine"), headers=s_headers(token))
    machine_id = fetch(settings, "SELECT machine_id FROM machines")[0][0]
    login(client)
    response = client.post(
        "/api/ledger/quarantine", json={"source_kind": "machine", "source_id": machine_id}
    )
    assert response.status_code == 201 and response.json()["project"] is None
    logout(client)
    assert client.get(URL, headers=s_headers(token)).json() == []
    assert (
        client.post(
            "/api/ledger/quarantine", json={"source_kind": "machine", "source_id": "x"}
        ).status_code
        == 401
    )


def test_what_the_kb_link_will_use(client: TestClient, settings: Settings) -> None:
    """PLAN-007's hooks: accepted decisions without a KB page, set_kb_ref,
    and the system append path for changes coming back from the KB."""
    from sqlalchemy.ext.asyncio import AsyncSession

    from beacon.ledger import append, queries
    from tests.board_helpers import run_db

    token = world(client)
    proposal = _propose(client, token)
    login(client)
    client.post(f"{URL}/{proposal['id']}/accept", json={})
    pid = fetch(settings, "SELECT project_id FROM projects")[0][0]

    async def missing(db: AsyncSession) -> list[str]:
        return [i.subject for i in await queries.accepted_without_kb_ref(db, pid)]

    assert run_db(settings, missing) == ["api/auth/token-ttl"]

    async def link(db: AsyncSession) -> append.Appended:
        assert await append.set_kb_ref(db, pid, "api/auth/token-ttl", "projects/demo/ADR-001")
        return await append.append_system(
            db,
            pid,
            type="decision",
            subject="api/auth/token-ttl",
            status="superseded",
            summary="ADR-001 superseded in the knowledge base",
            source="beacon://kb",
            trust="human",
        )

    added = run_db(settings, link)
    assert (added.entry.trust, added.entry.source) == ("human", "beacon://kb")
    assert run_db(settings, missing) == []
    current = client.get("/api/projects/demo/ledger/current").json()[0]
    assert current["kb_ref"] == "projects/demo/ADR-001"
