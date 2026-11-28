"""Shared helpers for the KB link tests: a fake KB with two project spaces,
and an app wired to it."""

from typing import cast

from fastapi import FastAPI
from fastapi.testclient import TestClient

from beacon.kb.base import KnowledgeBase
from tests.fakes.fake_kb import FakeKb

ADR_TEMPLATE = """---
tags: template
description: A new decision
frontmatter:
  decision_id: ADR-XXX
  date: "${date.today()}"
  status: proposed
  tags: [demo, decision]
---
# ADR-XXX: |^|

**Status: proposed.**

## Context
What is the issue?

## Options considered
- Option A

## Decision
What we decided.

## Consequences
What becomes easier or harder.

## Links
- none yet
"""


def seeded_kb() -> FakeKb:
    """A KB shaped like a real one: two projects, ADRs in both status
    styles, canonical pages, a template, and pages nobody links."""
    fake = FakeKb()
    fake.put_page("index", "# Home\n")
    fake.put_page("projects/demo/index", "---\ntitle: Demo project\n---\n# Demo\n")
    fake.put_page("projects/demo/00-Canonical/architecture", "# Architecture\n\nText.\n")
    fake.put_page(
        "projects/demo/30-Decisions/ADR-001-use-postgres",
        "---\ndecision_id: ADR-001\ndate: 2026-11-01\nstatus: accepted\n---\n"
        "# ADR-001: Use Postgres\n",
    )
    fake.put_page(
        "projects/demo/30-Decisions/ADR-002-pool-size",
        "# ADR-002: Pool size\n\n**Status:** Accepted\n\nBody.\n",
    )
    fake.put_page(
        "projects/demo/30-Decisions/ADR-003-cache",
        "# ADR-003: Cache\n\n**Status: proposed.** Waiting.\n",
    )
    fake.put_page("projects/demo/_templates/decision", ADR_TEMPLATE)
    fake.put_page("projects/demo/20-Research/notes", "# Notes\n")
    fake.put_page("projects/other/index", "# Other\n")
    fake.put_page("projects/other/30-Decisions/ADR-001-x", "---\nstatus: accepted\n---\n# X\n")
    fake.put_page("Library/Std/Lua", "-- not a project\n")
    return fake


def use_kb(client: TestClient, kb: KnowledgeBase | None) -> None:
    """Point a running test app at ``kb`` (a fake), or turn the KB off."""
    cast(FastAPI, client.app).state.kb = kb
