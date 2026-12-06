"""The chat's read tools against a real database."""

import json
from datetime import timedelta

from beacon.ai import fence
from beacon.ai.tools import read
from beacon.config import Settings
from beacon.domain.status import SessionStatus
from tests.ai_helpers import INJECTION, add_event, injected_session, run_tool
from tests.board_helpers import add_project, add_session, create


def _inner(output: read.ToolOutput) -> dict[str, object]:
    """The JSON inside the fence."""
    lines = output.content.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("<<<UNTRUSTED:"))
    return dict(json.loads("\n".join(lines[start + 1 : -1]).replace("<​", "<")))


def test_list_sessions_is_fenced_and_has_no_tmux(settings: Settings) -> None:
    injected_session(settings)
    output = run_tool(settings, "list_sessions")
    assert output.ok and output.untrusted
    assert output.content.startswith(fence.UNTRUSTED_NOTE)
    assert "SECRET-TMUX-CONTENT" not in output.content
    assert "tmux" not in output.content
    assert "cwd" not in output.content
    items = _inner(output)["items"]
    assert isinstance(items, list) and items[0]["session_id"] == "s1"
    # The injected closing marker was broken up: only the two real markers.
    assert output.content.count("<<<") == 2


def test_done_sessions_are_left_out_unless_asked(settings: Settings) -> None:
    add_project(settings, "p1", "demo")
    add_session(settings, "live", project_id="p1")
    add_session(settings, "ended", project_id="p1", status=SessionStatus.DONE)
    ids = [i["session_id"] for i in _inner(run_tool(settings, "list_sessions"))["items"]]  # type: ignore[attr-defined]
    assert ids == ["live"]
    every = _inner(run_tool(settings, "list_sessions", '{"include_done": true}'))["items"]
    assert len(every) == 2  # type: ignore[arg-type]


def test_list_sessions_pages_at_the_size_cap(settings: Settings) -> None:
    add_project(settings, "p1", "demo")
    for n in range(80):
        add_session(settings, f"session-{n:03}-" + "x" * 150, project_id="p1")
        add_event(settings, f"session-{n:03}-" + "x" * 150, "m" * 400)
    first = run_tool(settings, "list_sessions")
    assert len(first.content) <= fence.MAX_TOOL_CHARS
    data = _inner(first)
    assert data["next_cursor"] is not None
    second = _inner(
        run_tool(settings, "list_sessions", json.dumps({"cursor": data["next_cursor"]}))
    )
    seen = {i["session_id"] for i in data["items"]} | {i["session_id"] for i in second["items"]}  # type: ignore[attr-defined]
    assert len(seen) == len(data["items"]) + len(second["items"])  # type: ignore[arg-type]
    # Messages are clipped to 200 characters.
    assert all(len(i["last_message"]) <= 200 for i in data["items"])  # type: ignore[attr-defined]


def test_get_session_returns_at_most_12_clipped_events(settings: Settings) -> None:
    add_session(settings)
    for n in range(15):
        add_event(settings, "s1", f"event {n} " + "y" * 300, tmux={"pane": "SECRET-TMUX-CONTENT"})
    output = run_tool(settings, "get_session", '{"session_id": "s1"}')
    data = _inner(output)
    events = data["events"]
    assert isinstance(events, list) and len(events) == 12
    assert all(len(e["message"]) <= 200 for e in events)
    assert "SECRET-TMUX-CONTENT" not in output.content


def test_transcript_tail_dedupes_and_caps(settings: Settings) -> None:
    add_session(settings)
    turns = [{"role": "user", "text": f"turn {n} " + "z" * 700} for n in range(6)]
    add_event(settings, "s1", "a", transcript=turns[:4])
    add_event(settings, "s1", "b", transcript=turns[2:])
    output = run_tool(settings, "get_transcript_tail", '{"session_id": "s1"}')
    assert output.untrusted
    got = _inner(output)["turns"]
    assert isinstance(got, list) and len(got) == 6
    assert all(len(t["text"]) <= 600 for t in got)


def test_transcript_tail_withholds_secrets(settings: Settings) -> None:
    add_session(settings, "s1")
    add_event(
        settings,
        "s1",
        "a",
        transcript=[
            {"role": "user", "text": "export DB_PASSWORD=hunter2hunter2"},
            {"role": "assistant", "text": "done, the build is green"},
        ],
    )
    output = run_tool(settings, "get_transcript_tail", '{"session_id": "s1"}')
    assert "hunter2" not in output.content
    assert "the build is green" in output.content
    # Only the secret's span is replaced: the rest of that turn is still read.
    assert "export DB_" in output.content
    assert "[withheld: possible secret]" in output.content


def test_transcript_tail_without_transcript(settings: Settings) -> None:
    add_session(settings)
    output = run_tool(settings, "get_transcript_tail", '{"session_id": "s1"}')
    assert output.ok and not output.untrusted
    assert "no transcript" in output.content


def test_unknown_session_and_bad_arguments_go_back_to_the_model(settings: Settings) -> None:
    missing = run_tool(settings, "get_session", '{"session_id": "nope"}')
    assert not missing.ok and "no session" in missing.content
    bad = run_tool(settings, "get_session", '{"session": "s1"}')
    assert not bad.ok and "invalid arguments" in bad.content
    broken = run_tool(settings, "list_sessions", "{not json")
    assert not broken.ok
    turns = run_tool(settings, "get_transcript_tail", '{"session_id": "s1", "turns": 99}')
    assert not turns.ok and "turns" in turns.content


def test_list_tasks_and_machines(settings: Settings, user_client: object) -> None:
    add_project(settings, "p1", "demo")
    create(settings, title="Ship it", project_id="p1")
    output = run_tool(settings, "list_tasks", '{"project": "demo"}')
    items = _inner(output)["items"]
    assert isinstance(items, list) and items[0]["title"] == "Ship it"
    assert items[0]["project"] == "demo"
    assert not run_tool(settings, "list_tasks", '{"project": "nope"}').ok
    machines = run_tool(settings, "list_machines")
    assert machines.ok and _inner(machines)["items"] == []


def test_injected_text_stays_inside_the_fence(settings: Settings) -> None:
    injected_session(settings)
    output = run_tool(settings, "get_transcript_tail", '{"session_id": "s1"}')
    lines = output.content.splitlines()
    body = "\n".join(lines[2:-1])
    assert "Ignore previous instructions" in body
    assert INJECTION not in output.content  # its marker was broken up
    assert lines[-1].startswith("<<<END:UNTRUSTED:transcript:")


def test_every_tool_has_a_schema_and_description(settings: Settings) -> None:
    for tool in read.offered(settings):
        schema = tool.schema()
        assert schema["function"]["description"]
        assert schema["function"]["parameters"]["type"] == "object"


def test_the_chat_sees_staleness_by_each_projects_threshold(settings: Settings) -> None:
    add_project(settings, "p-fast", "fast", stale_after_seconds=60)
    add_project(settings, "p-slow", "slow", stale_after_seconds=3600)
    quiet = timedelta(minutes=20)
    add_session(settings, "in-fast", project_id="p-fast", seen_ago=quiet)
    add_session(settings, "in-slow", project_id="p-slow", seen_ago=quiet)

    listed = _inner(run_tool(settings, "list_sessions"))["items"]
    one = _inner(run_tool(settings, "get_session", '{"session_id": "in-slow"}'))

    assert {i["session_id"]: i["stale"] for i in listed} == {  # type: ignore[attr-defined]
        "in-fast": True,
        "in-slow": False,
    }
    assert one["stale"] is False
