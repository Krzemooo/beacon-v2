"""The secret scanner: what each rule catches, what it leaves alone, and redaction."""

import pytest

from beacon import secret_scan
from beacon.secret_scan import ENTRY_RULES, OUTBOUND_RULES, WITHHELD

# Synthetic values built from repeated characters: nothing here is a real credential.
TOKEN = "ghp_" + "a1" * 20


@pytest.mark.parametrize(
    ("text", "rule"),
    [
        ("-----BEGIN OPENSSH PRIVATE KEY-----", "private-key"),
        ("-----BEGIN PRIVATE KEY-----", "private-key"),
        ("-----END RSA PRIVATE KEY-----", "private-key-end"),
        ("MIIBVQIBADANBgkq\n-----END PRIVATE KEY-----", "private-key-end"),
        ("token ghp_" + "a" * 36, "github-token"),
        ("github_pat_" + "A1_" * 10, "github-pat"),
        ("key sk-" + "x" * 30, "api-key-sk"),
        ("sk-ant-" + "x" * 30, "api-key-sk"),
        ("AKIAABCDEFGHIJKLMNOP", "aws-access-key"),
        ("xoxb-1234567890-abc", "slack-token"),
        ("eyJhbGciOiJIUzI1.eyJzdWIiOiIxMjM0.SflKxwRJSMeKKF2QT4", "jwt"),
        ("bm_" + "k" * 30, "beacon-token"),
        # Provider prefixes.
        ("sk_live_" + "a" * 24, "stripe-key"),
        ("rk_live_" + "a" * 24, "stripe-key"),
        ("STRIPE_KEY_sk_live_" + "a" * 24, "stripe-key"),
        ("AIza" + "B" * 35, "google-api-key"),
        ("glpat-" + "a" * 20, "gitlab-token"),
        ("npm_" + "a" * 36, "npm-token"),
        ("hf_" + "a" * 34, "huggingface-token"),
        ("SG." + "a" * 22 + "." + "b" * 43, "sendgrid-key"),
        # Assignments, including environment-variable style names: the keyword
        # follows an underscore, which is not a word boundary.
        ("password=hunter2hunter2", "credential-assignment"),
        ("password=hunter22", "credential-assignment"),
        ("api_key: abcdefgh12345", "credential-assignment"),
        ("DB_PASSWORD=hunter2hunter2", "credential-assignment"),
        ("export STRIPE_SECRET=abcdef123456", "credential-assignment"),
        ("AWS_SECRET_ACCESS_KEY=abcd1234efgh5678", "credential-assignment"),
        ("MY_API_KEY: abcdef123456", "credential-assignment"),
        ("GITHUB_ACCESS_TOKEN='abcdef123456'", "credential-assignment"),
        ("SECRET_KEY=abcdef123456", "credential-assignment"),
        ("dbPassword = hunter2hunter2", "credential-assignment"),
        ('"password": "hunter2hunter2"', "credential-assignment"),
        ('"api_key": "abcdef123"', "credential-assignment"),
        ("passphrase: correct-horse-battery", "credential-assignment"),
        ("SSH_PASSPHRASE=hunter2hunter2", "credential-assignment"),
        ("pass_phrase = hunter2hunter2", "credential-assignment"),
        # A quoted value may contain spaces.
        ('password = "my secret phrase"', "credential-assignment"),
        ("DB_PASSWORD='my secret phrase'", "credential-assignment"),
        ('{"passphrase": "my secret phrase"}', "credential-assignment"),
        # JSON inside a string (tool-call arguments) escapes its quotes.
        ('{\\"password\\": \\"hunter2hunter2\\"}', "credential-assignment"),
        ('{\\"cmd\\": \\"DB_PASSWORD=\\\\\\"my secret phrase\\\\\\"\\"}', "credential-assignment"),
        ('PGPASSWORD=\\"hunter22\\" psql', "credential-assignment"),
        ('{\\"Authorization\\": \\"Basic dXNlcjpwYXNzd29yZA==\\"}', "authorization-basic"),
        # A real value that merely starts like a placeholder.
        ("password=$uper-secret-1", "credential-assignment"),
        ("password=$Secret123", "credential-assignment"),
        ("password={abcdef1234}", "credential-assignment"),
        ("password=<abcdef1234", "credential-assignment"),
        ("password=**hunter2hunter2", "credential-assignment"),
        ("password=xxxx1234real", "credential-assignment"),
        ("password=changeme123", "credential-assignment"),
        ("password=${abcdef", "credential-assignment"),
        # URLs and headers.
        ("https://user:pa55word@example.com/repo", "url-credentials"),
        ("redis://:hunter2hunter2@cache.example.com:6379/0", "url-credentials"),
        ("Authorization: Bearer abcdefghijklmnopqrstuvwxyz", "bearer-header"),
        ("curl -H 'Authorization: Bearer abcdefghijklmnopqrstuvwxyz'", "bearer-header"),
        ("Authorization: Basic dXNlcjpwYXNzd29yZA==", "authorization-basic"),
    ],
)
def test_entry_rules_catch(text: str, rule: str) -> None:
    found = secret_scan.scan(["clean", f"before {text} after"], ENTRY_RULES)
    assert found is not None
    assert found.name == rule


@pytest.mark.parametrize(
    "text",
    [
        "token = abcdefgh12345678",
        "GITHUB_TOKEN=abcdefgh12345678",
        "export NPM_TOKEN: abcdefgh12345678",
        '"token": "my secret phrase"',
        "token=$uper-secret-1",
        'GITHUB_TOKEN=\\"abcdefgh12345678\\"',
    ],
)
def test_token_assignment_is_outbound_only(text: str) -> None:
    assert secret_scan.scan([text], ENTRY_RULES) is None
    found = secret_scan.scan([text], OUTBOUND_RULES)
    assert found is not None
    assert found.name == "token-assignment"


def test_the_default_rules_are_the_outbound_ones() -> None:
    assert secret_scan.scan(["token = abcdefgh12345678"]) is not None


@pytest.mark.parametrize(
    "text",
    [
        "The token TTL is 15 minutes",
        "the token is in the vault",
        "set password=<your password> in .env",
        'password: \\"<your password>\\"',
        'SECRET_KEY=\\"${SECRET_KEY}\\"',
        "password: <see 1Password>",
        'password: "<your password>"',
        "BEACON_SECRET_KEY=${SECRET}",
        "SECRET_KEY=${SECRET_KEY}",
        "SECRET_KEY=$SECRET_KEY",
        "token: ${KB_SEARCH_TOKEN}",
        "GITHUB_TOKEN=${GITHUB_TOKEN}",
        "password={{ db_password }}",
        "password=********",
        "password=xxxxxxxx",
        "password=changeme",
        "PASSWORD=REDACTED",
        "password: redacted",
        "https://github.com/example/shop/pull/412",
        "sk-short",
        "Use sk-learn for this",
        "password_min_length: 12",
        "the password policy needs 12 characters",
        "the passphrase must be rotated",
        "pwd: ok",
        "Bearer auth is required",
        "Authorization: Basic auth is not used here",
        "max_tokens=100000",
        "max_tokens=100000000",
        "set BEACON_KB_SEARCH_TOKEN in .env",
        "redis://cache.example.com:6379/0",
        "http://localhost:8080/path",
        "sk_live_ keys are never logged",
        "AIza prefixes belong to one provider",
        "hf_transfer is enabled",
        "npm_config_cache is set",
        "SG.short.short",
        "glpat- tokens expire",
        "a.a.a.a.a.a.a.a.a.a.a",
    ],
)
def test_clean_text_passes(text: str) -> None:
    assert secret_scan.scan([text], OUTBOUND_RULES) is None


def test_scan_skips_empty_texts_and_reports_the_first_hit() -> None:
    found = secret_scan.scan(["", "fine", TOKEN, "password=hunter2hunter2"], ENTRY_RULES)
    assert found is not None
    assert found.name == "github-token"
    assert secret_scan.scan([""], ENTRY_RULES) is None


# --- redaction -------------------------------------------------------------------------


def test_redact_replaces_only_the_matching_span() -> None:
    out = secret_scan.redact("run: export DB_PASSWORD=hunter2hunter2 && make")
    assert out == f"run: export DB_{WITHHELD} && make"


def test_redact_replaces_every_span() -> None:
    out = secret_scan.redact(f"first {TOKEN} then password=hunter2hunter2 last")
    assert out == f"first {WITHHELD} then {WITHHELD} last"


def test_redact_merges_spans_that_overlap() -> None:
    # The token is matched by two rules: one marker, not two.
    assert secret_scan.redact(f"use token={TOKEN} now") == f"use {WITHHELD} now"


def test_redact_includes_a_quoted_value_with_spaces() -> None:
    out = secret_scan.redact('password = "my secret phrase" and more')
    assert out == f"{WITHHELD} and more"


def test_redact_leaves_clean_text_alone() -> None:
    text = "deploy finished, 3 tests failed; password=<your password>"
    assert secret_scan.redact(text) == text


@pytest.mark.parametrize(
    "text",
    [
        "before\n-----BEGIN RSA PRIVATE KEY-----\nMIIBVQIBADANBgkq\n"
        "-----END RSA PRIVATE KEY-----\nafter",
        "a body fragment\n-----END OPENSSH PRIVATE KEY-----",
    ],
    ids=["whole key", "footer only"],
)
def test_redact_drops_the_whole_text_for_a_private_key(text: str) -> None:
    # Replacing only the marker line would leave the key body behind.
    assert secret_scan.redact(text) == WITHHELD


def test_redact_is_idempotent() -> None:
    once = secret_scan.redact(f"export DB_PASSWORD=hunter2hunter2 {TOKEN}")
    assert secret_scan.redact(once) == once
    assert secret_scan.scan([once], OUTBOUND_RULES) is None


def test_redact_or_withhold_redacts_like_redact() -> None:
    text = f"export DB_PASSWORD=hunter2hunter2 {TOKEN}"
    assert secret_scan.redact_or_withhold(text) == secret_scan.redact(text)


def test_redact_or_withhold_withholds_the_whole_text_when_scanning_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(text: str, rules: object = None) -> str:
        raise RuntimeError("scanner failure")

    monkeypatch.setattr(secret_scan, "redact", broken)

    assert secret_scan.redact_or_withhold("any text at all") == WITHHELD
