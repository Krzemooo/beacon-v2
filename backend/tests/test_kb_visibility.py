"""What a decision's visibility means for the data derived from it: the ADR page
in the KB (pointers and search), the entry written when that page is retired,
and the compacted ledger view. A reader of the `cloud` audience must learn
nothing of a `lan-only` decision from any of them."""

import json
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.config import Settings
from beacon.kb import knowledge, poller, search
from beacon.ledger import queries
from beacon.main import create_app
from beacon.models import KbAdrRequest, LedgerCurrent, Project
from tests.ai_helpers import run_tool
from tests.board_helpers import run_db
from tests.conftest import make_event
from tests.kb_helpers import seeded_kb
from tests.ledger_helpers import REMOTE, body, lan_machine, s_headers, world
from tests.test_kb_adr import propose_and_accept, run
from tests.test_kb_knowledge import HEADER, _session_start
from tests.test_mcp import call_tool

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
SEARCH_URL = "http://kb-search.example:4100"
HUMAN_PAGE = "projects/demo/30-Decisions/ADR-001-use-postgres"


def link(settings: Settings) -> str:
    async def go(db: AsyncSession) -> str:
        project = (await db.scalars(select(Project).where(Project.slug == "demo"))).one()
        project.kb_path = "projects/demo"
        return project.project_id

    return run_db(settings, go)


class Adrs:
    """The demo project (one repository, a cloud machine and a lan machine) linked to its KB
    space, with one shared and one lan-only decision, each with its ADR page in the (fake) KB,
    and the pages indexed."""

    def __init__(self, settings: Settings, client: TestClient) -> None:
        self.settings = settings
        self.fake = seeded_kb()
        self.cloud = world(client)
        self.lan = lan_machine(client)
        self.project_id = link(settings)
        self.index()  # the human-written pages
        propose_and_accept(settings, self.project_id, "shared", subject="db/shared")
        propose_and_accept(settings, self.project_id, "lan-only", subject="db/internal")
        for request in self.requests():
            run(settings, self.fake.kb(), request.id)
        self.index()
        by_subject = {r.subject: r.kb_ref for r in self.requests()}
        assert by_subject["db/shared"] and by_subject["db/internal"]
        self.shared_page: str = by_subject["db/shared"]
        self.lan_page: str = by_subject["db/internal"]

    def requests(self) -> list[KbAdrRequest]:
        async def go(db: AsyncSession) -> list[KbAdrRequest]:
            return list(await db.scalars(select(KbAdrRequest).order_by(KbAdrRequest.id)))

        return run_db(self.settings, go)

    def index(self) -> poller.PollReport:
        async def go(db: AsyncSession) -> poller.PollReport:
            return await poller.poll(db, self.fake.kb(writable=False), now=NOW)

        return run_db(self.settings, go)


@pytest.fixture
def adrs(settings: Settings, client: TestClient) -> Adrs:
    return Adrs(settings, client)


def pointers(settings: Settings, project_id: str, audience: Any) -> str:
    async def go(db: AsyncSession) -> str:
        return await knowledge.project_knowledge(db, project_id, 10_000, audience)

    return run_db(settings, go)


# --- the pointers every session starts with ---------------------------------------


def test_pointers_leave_out_an_adr_made_from_a_lan_only_decision_for_the_cloud(
    adrs: Adrs,
) -> None:
    text = pointers(adrs.settings, adrs.project_id, "cloud")

    assert adrs.shared_page in text
    assert HUMAN_PAGE in text  # a page a human wrote is not derived from a ledger entry
    assert adrs.lan_page not in text
    assert "Pool size 8" in text  # the shared decision's own title is still there


def test_pointers_keep_every_adr_for_the_lan_audience(adrs: Adrs) -> None:
    text = pointers(adrs.settings, adrs.project_id, "lan")

    assert adrs.shared_page in text and adrs.lan_page in text


def _pointers_on(settings: Settings) -> Settings:
    return settings.model_copy(
        update={"kb_url": "http://kb.example:3000/.fs", "kb_pointers_enabled": True}
    )


def test_session_start_of_a_cloud_machine_does_not_point_to_a_lan_only_adr(
    adrs: Adrs,
) -> None:
    with TestClient(create_app(_pointers_on(adrs.settings))) as client:
        context = _session_start(client, "s-2")

    assert context is not None and adrs.shared_page in context
    assert adrs.lan_page not in context


def test_session_start_of_a_lan_machine_points_to_a_lan_only_adr(adrs: Adrs) -> None:
    event = make_event(
        machine="lan-box",
        session_id="s-lan-start",
        hook_event_name="SessionStart",
        status="idle",
        git_remote=REMOTE,
    )
    with TestClient(create_app(_pointers_on(adrs.settings))) as client:
        response = client.post(
            "/events", json=event, headers={"Authorization": f"Bearer {adrs.lan}", **HEADER}
        )

    context = response.json()["hook_output"]["hookSpecificOutput"]["additionalContext"]
    assert adrs.lan_page in context and adrs.shared_page in context


# --- KB search --------------------------------------------------------------------


def _service(paths: list[str]) -> Callable[[httpx2.Request], httpx2.Response]:
    hits = [{"score": 0.9, "path": f"{p}.md", "heading": "Decision", "text": "t"} for p in paths]

    def handle(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"results": hits[: int(request.url.params["n"])]})

    return handle


@pytest.fixture
def search_on(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Settings:
    return settings.model_copy(
        update={"kb_search_url": SEARCH_URL, "kb_search_token": SecretStr("t")}
    )


@pytest.fixture
def search_client(search_on: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(search_on)) as client:
        yield client


def _hit_paths(result: dict[str, Any]) -> list[str]:
    assert not result.get("isError"), result
    return [hit["path"] for hit in result["structuredContent"]["results"]]


def test_the_search_tool_hides_a_lan_only_adr_from_a_cloud_machine_and_shows_it_to_a_lan_one(
    adrs: Adrs, search_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        search,
        "transport",
        httpx2.MockTransport(_service([adrs.lan_page, adrs.shared_page, HUMAN_PAGE])),
    )

    as_cloud = call_tool(
        search_client, adrs.cloud, "kb_search", {"query": "pool"}, {"X-Beacon-Session": "s-1"}
    )
    as_lan = call_tool(
        search_client, adrs.lan, "kb_search", {"query": "pool"}, {"X-Beacon-Session": "s-local"}
    )

    assert _hit_paths(as_cloud) == [adrs.shared_page, HUMAN_PAGE]
    assert _hit_paths(as_lan) == [adrs.lan_page, adrs.shared_page, HUMAN_PAGE]


@pytest.mark.parametrize(
    ("audience", "expect_lan_page"), [("cloud", False), ("lan", True)], ids=["cloud", "lan"]
)
def test_the_chat_search_tool_follows_the_configured_ledger_audience(
    adrs: Adrs,
    search_on: Settings,
    monkeypatch: pytest.MonkeyPatch,
    audience: str,
    expect_lan_page: bool,
) -> None:
    monkeypatch.setattr(
        search, "transport", httpx2.MockTransport(_service([adrs.lan_page, adrs.shared_page]))
    )
    configured = search_on.model_copy(update={"ai_ledger_audience": audience})

    out = run_tool(configured, "search_kb", json.dumps({"query": "pool"}))

    assert out.ok
    assert (adrs.lan_page in out.content) is expect_lan_page
    assert adrs.shared_page in out.content


# --- the entry written when an ADR is retired in the KB ------------------------------


def _decisions(settings: Settings, project_id: str) -> list[queries.Entry]:
    async def go(db: AsyncSession) -> list[queries.Entry]:
        return await queries.tail(
            db,
            project_id,
            now=NOW,
            audience=None,
            types=["decision"],
            include_hidden=True,
        )

    return [e for e in run_db(settings, go) if e.source == poller.KB_SOURCE]


def _retire(adrs: Adrs, page: str) -> None:
    adrs.fake.human_edit(page, "---\nstatus: superseded\n---\n# ADR: retired\n")
    assert adrs.index().transitions == [(page, "accepted", "superseded")]


def test_retiring_a_lan_only_adr_writes_a_lan_only_entry(adrs: Adrs) -> None:
    _retire(adrs, adrs.lan_page)

    [entry] = _decisions(adrs.settings, adrs.project_id)

    assert entry.visibility == "lan-only"
    assert entry.subject == "db/internal"


def test_retiring_a_shared_adr_writes_a_shared_entry(adrs: Adrs) -> None:
    _retire(adrs, adrs.shared_page)

    [entry] = _decisions(adrs.settings, adrs.project_id)

    assert entry.visibility == "shared"


def test_retiring_a_page_a_human_wrote_writes_a_shared_entry(adrs: Adrs) -> None:
    _retire(adrs, HUMAN_PAGE)

    [entry] = _decisions(adrs.settings, adrs.project_id)

    assert entry.visibility == "shared"


def test_a_retired_lan_only_adr_entry_is_not_read_by_a_cloud_machine(
    adrs: Adrs, client: TestClient
) -> None:
    _retire(adrs, adrs.lan_page)

    seen = client.get("/api/ledger/entries?types=decision", headers=s_headers(adrs.cloud)).json()

    assert [e for e in seen if e["source"] == poller.KB_SOURCE] == []


# --- the compacted view and single-entry reads, per machine audience --------------------


def _post(client: TestClient, token: str, **fields: Any) -> dict[str, Any]:
    response = client.post("/api/ledger/entries", json=body(**fields), headers=s_headers(token))
    assert response.status_code == 201, response.text
    entry: dict[str, Any] = response.json()
    return entry


def _two_decisions(client: TestClient, token: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """One shared and one lan-only decision, written by the cloud machine."""
    shared = _post(client, token, type="decision", subject="db/shared", summary="open decision")
    hidden = _post(
        client,
        token,
        type="decision",
        subject="db/internal",
        summary="internal decision",
        visibility="lan-only",
    )
    return shared, hidden


@pytest.fixture
def machines(client: TestClient) -> tuple[str, str]:
    """(cloud machine token, lan machine token), both with a session in the demo project."""
    cloud = world(client)
    return cloud, lan_machine(client)


def _current(client: TestClient, headers: dict[str, str]) -> list[dict[str, Any]]:
    response = client.get("/api/projects/demo/ledger/current", headers=headers)
    assert response.status_code == 200, response.text
    items: list[dict[str, Any]] = response.json()
    return items


def test_current_leaves_out_subjects_a_cloud_machine_may_not_read(
    client: TestClient, machines: tuple[str, str]
) -> None:
    cloud, lan = machines
    _two_decisions(client, cloud)

    as_cloud = _current(client, s_headers(cloud))
    as_lan = _current(client, s_headers(lan, "s-local"))

    assert [i["subject"] for i in as_cloud] == ["db/shared"]
    assert [i["subject"] for i in as_lan] == ["db/internal", "db/shared"]
    assert "internal" not in json.dumps(as_cloud)


def test_current_blanks_the_kb_page_of_a_hidden_decision(
    settings: Settings, client: TestClient, machines: tuple[str, str]
) -> None:
    cloud, lan = machines
    _two_decisions(client, cloud)

    async def point_at_pages(db: AsyncSession) -> None:
        for subject in ("db/shared", "db/internal"):
            row = await db.get_one(LedgerCurrent, (project_id, subject))
            row.kb_ref = f"projects/demo/30-Decisions/ADR-9-{subject.split('/')[1]}"
            row.accepted_seq = row.latest_seq
            row.accepted_entry_id = "x"

    async def project(db: AsyncSession) -> str:
        return (await db.scalars(select(Project.project_id))).one()

    project_id = run_db(settings, project)
    run_db(settings, point_at_pages)

    assert {i["subject"]: i["kb_ref"] for i in _current(client, s_headers(lan, "s-local"))} == {
        "db/internal": "projects/demo/30-Decisions/ADR-9-internal",
        "db/shared": "projects/demo/30-Decisions/ADR-9-shared",
    }
    assert {i["subject"]: i["kb_ref"] for i in _current(client, s_headers(cloud))} == {
        "db/shared": "projects/demo/30-Decisions/ADR-9-shared"
    }


def test_a_lan_only_entry_is_found_by_id_only_by_a_lan_machine(
    client: TestClient, machines: tuple[str, str]
) -> None:
    cloud, lan = machines
    shared, hidden = _two_decisions(client, cloud)
    url = "/api/projects/demo/ledger/entries/"

    assert client.get(url + shared["id"], headers=s_headers(cloud)).status_code == 200
    assert client.get(url + hidden["id"], headers=s_headers(cloud)).status_code == 404
    assert client.get(url + hidden["id"], headers=s_headers(lan, "s-local")).status_code == 200


def test_search_returns_a_lan_only_entry_only_to_a_lan_machine(
    client: TestClient, machines: tuple[str, str]
) -> None:
    cloud, lan = machines
    _two_decisions(client, cloud)
    url = "/api/projects/demo/ledger/search?q=decision"

    as_cloud = client.get(url, headers=s_headers(cloud)).json()
    as_lan = client.get(url, headers=s_headers(lan, "s-local")).json()

    assert [e["summary"] for e in as_cloud] == ["open decision"]
    assert sorted(e["summary"] for e in as_lan) == ["internal decision", "open decision"]
