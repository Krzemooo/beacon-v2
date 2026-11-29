"""The KB export's secret scan and the sanitiser for agent text."""

import pytest

from beacon.kb import sanitize, secrets


@pytest.mark.parametrize(
    ("text", "rule"),
    [
        ("-----BEGIN OPENSSH PRIVATE KEY-----", "private-key"),
        ("token ghp_" + "a" * 36, "github-token"),
        ("github_pat_" + "A1_" * 10, "github-pat"),
        ("key sk-" + "x" * 30, "api-key-sk"),
        ("AKIAABCDEFGHIJKLMNOP", "aws-access-key"),
        ("xoxb-1234567890-abc", "slack-token"),
        ("eyJhbGciOiJIUzI1.eyJzdWIiOiIxMjM0.SflKxwRJSMeKKF2QT4", "jwt"),
        ("bm_" + "k" * 30, "beacon-token"),
        ("password=hunter2hunter2", "credential-assignment"),
        ("api_key: abcdefgh12345", "credential-assignment"),
        ("https://user:pa55word@example.com/repo", "url-credentials"),
        ("Authorization: Bearer abcdefghijklmnopqrstuvwxyz", "bearer-header"),
        ("token = abcdefgh12345678", "token-assignment"),
        ("GITHUB_TOKEN=abcdefgh12345678", "token-assignment"),
        ("export NPM_TOKEN: abcdefgh12345678", "token-assignment"),
        ("DB_PASSWORD=hunter2hunter2", "credential-assignment"),
        ("Authorization: Basic dXNlcjpwYXNzd29yZA==", "authorization-basic"),
    ],
)
def test_every_rule_matches(text: str, rule: str) -> None:
    found = secrets.scan(["clean", text])
    assert found is not None
    assert found.name == rule


@pytest.mark.parametrize(
    "text",
    [
        "password: <see 1Password>",
        "token: ${KB_SEARCH_TOKEN}",
        "the token is in the vault",
        "Bearer auth is required",
        "Use sk-learn for this",
        "set BEACON_KB_SEARCH_TOKEN in .env",
        "max_tokens=100000000",
        "GITHUB_TOKEN=${GITHUB_TOKEN}",
    ],
)
def test_non_matches(text: str) -> None:
    assert secrets.scan([text]) is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("plain text", "plain text"),
        ("two\nlines\r\nand\ttabs", "two lines and tabs"),
        # Space Lua: an inline expression and a fenced block.
        ("${os.execute('x')}", "\\$\\{os.execute('x')\\}"),
        ("```space-lua\nprint(1)\n```", "\\`\\`\\`space-lua print(1) \\`\\`\\`"),
        # Links, transclusions, attributes, tags, command buttons.
        ("see [[secret/page]]", "see \\[\\[secret/page\\]\\]"),
        ("![[other/page]]", "\\!\\[\\[other/page\\]\\]"),
        ("[status: done]", "\\[status: done\\]"),
        ("#urgent fix", "\\#urgent fix"),
        ("{[Page: Delete]}", "\\{\\[Page: Delete\\]\\}"),
        ("{{template}}", "\\{\\{template\\}\\}"),
        # HTML and an agent's own escape attempt.
        ("<script>alert(1)</script>", "&lt;script&gt;alert(1)&lt;/script&gt;"),
        ("\\[[x]]", "\\\\\\[\\[x\\]\\]"),
        # A front-matter fence or a rule at the start of a line.
        ("---", "\\---"),
        ("1. not a list", "\\1. not a list"),
        ("a\x00b c", "a b c"),
    ],
)
def test_inline(text: str, expected: str) -> None:
    assert sanitize.inline(text) == expected


def test_inline_is_capped_before_escaping() -> None:
    assert sanitize.inline("x" * 500) == "x" * 199 + "…"
    # Escapes are added after the cut, so one is never split in half.
    assert sanitize.inline("[" * 300).endswith("\\[…")


def test_block_keeps_lines_and_escapes_each() -> None:
    text = "Intro\n\n\n\n## Not a heading\n---\n```space-lua\nos.exit()\n```"
    assert sanitize.block(text) == (
        "Intro\n\n\\#\\# Not a heading\n\\---\n\\`\\`\\`space-lua\nos.exit()\n\\`\\`\\`"
    )


def test_link_alias() -> None:
    assert sanitize.link_alias("ADR-001: [[evil]]|x ${y}") == "ADR-001: evilx y"


def test_tilde_fences_are_inert_too() -> None:
    # CommonMark also opens a fenced block with "~~~"; a space-lua block
    # opened that way would run in the owner's browser like a backtick one.
    text = "~~~space-lua\nos.exit()\n~~~"
    assert sanitize.block(text) == "\\~\\~\\~space-lua\nos.exit()\n\\~\\~\\~"
    assert "~~~" not in sanitize.inline(text)
