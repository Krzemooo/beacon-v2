"""Application settings, read from environment variables.

Every setting is an env var prefixed with ``BEACON_`` (``database_url`` is read
from ``BEACON_DATABASE_URL``). pydantic-settings parses and validates them once,
so the rest of the code receives typed values instead of raw strings.
"""

from datetime import timedelta
from functools import lru_cache
from pathlib import Path
from typing import Literal, Self

from pydantic import Field, SecretStr, ValidationInfo, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from beacon.domain.audience import DEFAULT_AUDIENCE, Audience
from beacon.limits import DEFAULT_MAX_BODY_BYTES
from beacon.security import origin_of


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="BEACON_",
        env_file=".env",
        extra="ignore",
        # compose.yaml passes a variable you did not set as an empty string.
        # Read that as "not set", so the default below applies.
        env_ignore_empty=True,
    )

    # SQLAlchemy URL. The "+asyncpg" part selects the async driver; Alembic
    # uses the same URL, so there is exactly one place to configure the DB.
    database_url: str = "postgresql+asyncpg://beacon:beacon@localhost:5432/beacon"

    # How long /api/health waits for the database before reporting it down.
    db_health_timeout_seconds: float = 2.0

    # Directory with the built web panel (frontend/dist). Unset in local
    # development, where Vite serves the panel itself and proxies /api here.
    static_dir: Path | None = None

    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"

    # --- ingest -------------------------------------------------------------
    # Shared secret reporters use to mint per-session HMAC tokens (same scheme
    # and same variable as Beacon v1, so already-wired machines keep working).
    # Unset means HMAC tokens are refused, never accepted with a default key.
    # SecretStr keeps the value out of reprs, logs and tracebacks; read it
    # with `.get_secret_value()`.
    ingest_secret: SecretStr | None = None

    # A live session that has not reported for this long is shown as stale
    # (and loses its task lease). The default: a project may set its own
    # (projects.stale_after_seconds, through PATCH /api/projects/{slug}).
    stale_after_seconds: int = 900

    # --- panel login --------------------------------------------------------
    # scrypt hash of the panel password, made by `beacon-hash-password`.
    # Unset (or no secret_key) means the panel refuses every request: an
    # unconfigured deployment is closed, not open.
    panel_password_hash: SecretStr | None = None
    # Signs the login cookie. Any long random string (`openssl rand -hex 32`).
    # Changing it logs everyone out.
    secret_key: SecretStr | None = None
    login_max_age_days: int = 30

    # --- request limits -----------------------------------------------------
    # Largest accepted request body. See beacon.limits for how the default
    # was chosen; raise it only if legitimate requests are rejected with 413.
    max_body_bytes: int = Field(default=DEFAULT_MAX_BODY_BYTES, gt=0)

    # --- enrollment ---------------------------------------------------------
    # The address machines use to reach Beacon, baked into the install
    # command. Unset: taken from each request (the address the panel was
    # opened at), which is right unless a proxy hides the real one.
    public_url: str | None = None
    # Where the reporter files served by /reporter/* live. Unset: the
    # repository's reporter/ directory (development), /app/reporter in the image.
    reporter_dir: Path = Path(__file__).resolve().parents[3] / "reporter"

    # --- hook output ------------------------------------------------------
    # What Beacon may answer to a hook (POST /events with the
    # X-Beacon-Hook-Output header). Every switch is off until turned on:
    # text injected into a running session is the most sensitive thing
    # Beacon does, so a fresh deployment injects nothing.
    # Board directives (task briefs, replies to a session) on SessionStart /
    # Stop / UserPromptSubmit.
    directives_enabled: bool = False
    # Auto-allow permission prompts for tools a task was granted.
    permissions_enabled: bool = False
    # How long an undelivered Board directive (a brief, a reply) waits for a
    # hook that can carry it before it expires.
    directive_ttl_seconds: int = Field(default=3600, ge=60)
    # How long the tool grants made when a task with permitted_tools is
    # assigned last (they also end when the task is released).
    tool_grant_ttl_seconds: int = Field(default=1800, ge=60, le=86_400)
    # The longest grant answer_permission may make (a human approving one
    # tool for the session's next requests).
    permission_answer_ttl_seconds: int = Field(default=600, ge=60, le=86_400)
    # How often the worker takes tasks back from sessions that went quiet
    # (their project's threshold, else stale_after_seconds) or ended.
    lease_sweep_interval_seconds: float = Field(default=60, gt=0)
    # Tasks one session may file in an hour (MCP task_create); more are refused.
    task_create_per_hour: int = Field(default=10, ge=1)
    # The agent ledger's digest on SessionStart.
    ledger_digest_enabled: bool = False
    # The one-time "log what you found" nudge on Stop. Off by default: it
    # keeps a session going for one more turn.
    ledger_nudge_enabled: bool = False
    # ... sent only to sessions with at least this many events and no entry.
    ledger_nudge_min_events: int = Field(default=20, ge=1)
    # Tell a starting session its Beacon session id and project.
    hook_project_notice: bool = False
    # How long stored hook answers are kept for replaying retried POSTs.
    hook_outputs_retention_days: int = Field(default=7, ge=1)

    # --- agent ledger -----------------------------------------------------------
    # `status` entries are visible this many days ...
    ledger_status_ttl_days: int = Field(default=7, ge=1, le=365)
    # ... and their day partitions are dropped after this many.
    ledger_ephemeral_retention_days: int = Field(default=30, ge=1, le=3650)
    # Appends per session per minute (429 beyond).
    ledger_append_per_min: int = Field(default=30, ge=1)
    # A checkpoint is written after this many new entries (and at most once
    # a day otherwise, when anything changed).
    ledger_checkpoint_every: int = Field(default=200, ge=10)

    # --- knowledge base (KB link, docs/kb.md) ----------------------------------
    # Off until configured: no URL means no KB traffic at all.
    # Where Beacon reads the KB: a SilverBullet ``.fs`` API base
    # (``http://kb.example:3000/.fs``) or a markdown folder (``file:///kb``).
    kb_url: str | None = None
    # Where Beacon writes (its own ``80-Agents/`` pages and new ADRs).
    # Normally the same as kb_url; unset means Beacon only reads.
    kb_write_url: str | None = None
    # A kb-search style semantic search API (``GET /search?q=&n=``). Unset:
    # no ``kb_search`` MCP tool.
    kb_search_url: str | None = None
    # Sent as ``Authorization: Bearer`` to kb_search_url. A secret, never a
    # part of the URL (URLs end up in logs).
    kb_search_token: SecretStr | None = None
    # Where a human opens a page (the KB's web UI); used for links in the
    # panel. Unset: page paths are shown as plain text.
    kb_browse_url: str | None = None
    # Add a "Project knowledge" section (accepted ADRs, canonical pages) to
    # the SessionStart answer of sessions in a linked project. Off by
    # default, like every other hook switch.
    kb_pointers_enabled: bool = False

    # --- LLM call traces (Arize Phoenix) ---------------------------------------------
    # Off until configured: no URL means Beacon never contacts a tracing
    # server. The base URL of the Phoenix HTTP API as Beacon's own
    # containers reach it (``http://phoenix:6006``).
    phoenix_url: str | None = None
    # Sent as ``Authorization: Bearer``. Optional: a Phoenix without
    # authentication needs none. A read-only key is enough.
    phoenix_api_key: SecretStr | None = None
    # The Phoenix project the LLM calls are read from.
    phoenix_project: str = "default"
    # Where a human opens Phoenix in a browser (it may differ from
    # phoenix_url). Unset: the panel shows no links into Phoenix.
    phoenix_browse_url: str | None = None

    # --- MCP ------------------------------------------------------------------
    # Serve Beacon's MCP tools at /mcp. On by default, unlike the hook
    # switches above: every call still needs an enrolled machine's token (or
    # one of that machine's sessions), so a deployment with no machines
    # exposes nothing. Set to false to make /mcp a plain 404.
    mcp_enabled: bool = True

    # --- AI chat and retrieval (docs/ai.md) -----------------------------------
    # Any OpenAI-compatible endpoint (LiteLLM, llama.cpp, Ollama, a hosted
    # API): ``https://llm.example/v1``. Unset means AI is off: no chat, no
    # embeddings, no model calls of any kind, and everything else works.
    ai_base_url: str | None = None
    # Sent as the bearer token. Optional: a local server may need none.
    ai_api_key: SecretStr | None = None
    # The orchestrator's model (the chat). Required once ai_base_url is set.
    ai_model: str | None = None
    # One-line alert summaries and chat summaries. Unset: ai_model.
    ai_fast_model: str | None = None
    # Embeddings for search_history. Unset: history search is full-text only.
    ai_embed_model: str | None = None
    # The models offered in the chat's per-conversation switch,
    # comma-separated. Unset: only ai_model.
    ai_models: str | None = None
    # Prompt budgets in tokens, per model class (local models differ).
    ai_context_tokens: int = Field(default=32768, ge=2048)
    ai_fast_context_tokens: int = Field(default=16384, ge=2048)
    # Prepended to search *queries* only, never to stored documents. Some
    # embedders want an instruction there (Qwen3-Embedding does); most want
    # nothing.
    ai_embed_query_prefix: str = ""
    # How long a proposal waits for a click before it expires
    # (answer_permission uses permission_answer_ttl_seconds instead).
    ai_proposal_ttl_seconds: int = Field(default=86_400, ge=60)
    # Which agent-ledger entries the chat model may read: "cloud" (shared
    # only) unless every model behind ai_base_url runs inside your network,
    # in which case "lan" also lets it read lan-only and private entries.
    ai_ledger_audience: Audience = DEFAULT_AUDIENCE

    # --- machine agent (docs/agent.md) -----------------------------------------
    # The master switch for beacon-agent connections. Off: /api/agent/ws
    # refuses every agent and nothing can be dispatched, whatever the
    # per-machine toggles say. Each machine must also be enabled in the panel.
    agent_enabled: bool = False
    # How long a write action (start, send, stop) may wait to be delivered
    # and acknowledged before it expires; it is never run later than this.
    agent_action_ttl_seconds: int = Field(default=60, ge=10, le=600)
    # The same for list_sessions (a read, useless when late).
    agent_list_ttl_seconds: int = Field(default=15, ge=5, le=600)

    # --- GitHub App: task pull requests and reviews (docs/github.md) ----------
    # The master switch. Off: Beacon never calls GitHub; tasks still get their
    # branch name in the brief, but no pull request is found, opened or reviewed.
    github_enabled: bool = False
    # GitHub's REST API (GitHub Enterprise: https://<host>/api/v3).
    github_api_url: str = "https://api.github.com"
    # The host normalised remotes of reviewable repositories start with.
    github_host: str = "github.com"
    # The App's id, its private key (a PEM file, mounted read-only) and the
    # id of its installation on the account that owns the repositories.
    github_app_id: str | None = None
    github_private_key_file: Path | None = None
    github_installation_id: int | None = None
    # How often the worker looks for the pull requests of tasks with a branch.
    github_pr_poll_seconds: int = Field(default=120, ge=30, le=3600)

    # --- the review model (docs/github.md#the-review-model) -------------------
    # Any OpenAI-compatible endpoint, separate from the chat's: it reads a
    # pull request's diff and the project's review guidelines, nothing else
    # of the task. Unset: no model review.
    review_ai_base_url: str | None = None
    review_ai_api_key: SecretStr | None = None
    review_ai_model: str | None = None
    # Its context window in tokens: one changed file, its diff and the code
    # around it (the whole file, its tests, its usages) must fit with the answer.
    review_ai_context_tokens: int = Field(default=65536, ge=4096)
    # Room kept for the answer, thinking included (a reasoning model spends
    # most of it thinking); at most a quarter of the context.
    review_ai_answer_tokens: int = Field(default=12288, ge=1024)

    # --- worker -------------------------------------------------------------
    # How long the worker sleeps when no job is due.
    worker_poll_seconds: float = 2.0
    # A claimed job is leased this long, renewed while it runs; a worker that
    # dies mid-job loses it and another worker retries it after the lease runs
    # out.
    job_lease_seconds: float = 300
    # How long one attempt of a job may run, unless the job or its kind says
    # otherwise.
    job_timeout_seconds: float = Field(default=300, gt=0)
    # Touched on every loop and while a job runs; `beacon-worker healthcheck`
    # reads its age.
    worker_heartbeat_file: Path = Path("/tmp/beacon-worker.heartbeat")
    # Where the migrations are described, so the worker can refuse to run
    # against an older schema. Unset: the repository's backend/alembic.ini
    # (development); /app/alembic.ini in the image.
    alembic_ini: Path = Path(__file__).resolve().parents[2] / "alembic.ini"

    # Code that checks a secret asks "is it None?", so a blank one must become
    # None: a key made from an empty string is one anybody can compute.
    # `env_ignore_empty` does not cover blanks made of spaces, or values passed
    # to Settings(...) directly. A "field validator" runs on each listed field
    # after pydantic has converted it to its type.
    @field_validator(
        "ingest_secret",
        "panel_password_hash",
        "secret_key",
        "kb_search_token",
        "ai_api_key",
        "phoenix_api_key",
        "review_ai_api_key",
    )
    @classmethod
    def blank_secret_is_unset(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None or not value.get_secret_value().strip():
            return None
        return value

    @field_validator("public_url")
    @classmethod
    def public_url_is_an_http_address(cls, value: str | None) -> str | None:
        """Refused at start if it cannot work: it names the address machines
        use and the origin the panel may post from behind a proxy, and a value
        without a scheme would silently disable the latter."""
        if value is None or not value.strip():
            return None
        value = value.strip().rstrip("/")
        if origin_of(value) is None:
            raise ValueError("BEACON_PUBLIC_URL must be an http:// or https:// address")
        return value

    @field_validator("log_level", mode="before")
    @classmethod
    def log_level_any_case(cls, value: object) -> object:
        # "debug" is what people type; the logging module wants upper case.
        return value.strip().upper() if isinstance(value, str) else value

    @field_validator("kb_url", "kb_write_url", "kb_search_url", "kb_browse_url")
    @classmethod
    def kb_url_scheme(cls, value: str | None) -> str | None:
        """A KB address is http(s) or file; anything else is refused at
        start, not at the first poll. A trailing slash is dropped so paths
        can be joined with one."""
        if value is None or not value.strip():
            return None
        value = value.strip().rstrip("/")
        if not value.startswith(("http://", "https://", "file:///")):
            raise ValueError("a KB URL starts with http://, https:// or file:///")
        return value

    @field_validator("ai_base_url", "review_ai_base_url", "github_api_url")
    @classmethod
    def ai_url_scheme(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is None or not value.strip():
            return None
        value = value.strip().rstrip("/")
        if not value.startswith(("http://", "https://")):
            name = str(info.field_name).upper()
            raise ValueError(f"BEACON_{name} starts with http:// or https://")
        return value

    @field_validator("phoenix_url", "phoenix_browse_url")
    @classmethod
    def phoenix_url_scheme(cls, value: str | None, info: ValidationInfo) -> str | None:
        """Refused at start if it cannot work; a trailing slash is dropped so
        paths can be joined with one."""
        if value is None or not value.strip():
            return None
        value = value.strip().rstrip("/")
        if not value.startswith(("http://", "https://")):
            name = str(info.field_name).upper()
            raise ValueError(f"BEACON_{name} starts with http:// or https://")
        return value

    @field_validator("phoenix_project")
    @classmethod
    def blank_phoenix_project_is_the_default(cls, value: str) -> str:
        # "   " is not a project name; fall back like an unset variable does.
        return value.strip() or "default"

    @field_validator("phoenix_project")
    @classmethod
    def phoenix_project_has_no_slash(cls, value: str) -> str:
        # Refused at start: Phoenix decodes an escaped "/" before it matches its
        # routes, so no request can reach such a project (Phoenix answers with
        # its web page instead).
        if "/" in value:
            raise ValueError(
                "BEACON_PHOENIX_PROJECT cannot contain '/': "
                "Phoenix's API cannot reach such a project"
            )
        return value

    # A "model validator" runs once all fields are set, so it can check
    # fields against each other. mode="after" gets the built Settings.
    @model_validator(mode="after")
    def ai_needs_a_model(self) -> Self:
        if self.ai_base_url is not None and not (self.ai_model or "").strip():
            raise ValueError("BEACON_AI_BASE_URL is set but BEACON_AI_MODEL is not")
        return self

    @model_validator(mode="after")
    def review_ai_needs_a_model(self) -> Self:
        if self.review_ai_base_url is not None and not (self.review_ai_model or "").strip():
            raise ValueError("BEACON_REVIEW_AI_BASE_URL is set but BEACON_REVIEW_AI_MODEL is not")
        return self

    @model_validator(mode="after")
    def github_needs_its_app(self) -> Self:
        """Refused at start rather than at the first call: an App needs all three."""
        if self.github_enabled and (
            not (self.github_app_id or "").strip()
            or self.github_private_key_file is None
            or self.github_installation_id is None
        ):
            raise ValueError(
                "BEACON_GITHUB_ENABLED needs BEACON_GITHUB_APP_ID, "
                "BEACON_GITHUB_PRIVATE_KEY_FILE and BEACON_GITHUB_INSTALLATION_ID"
            )
        return self

    @model_validator(mode="after")
    def status_entries_outlive_nothing(self) -> Self:
        # Day partitions are dropped after the retention period: a status
        # entry still visible by its TTL would disappear with them.
        if self.ledger_status_ttl_days > self.ledger_ephemeral_retention_days:
            raise ValueError(
                "BEACON_LEDGER_STATUS_TTL_DAYS must not exceed "
                "BEACON_LEDGER_EPHEMERAL_RETENTION_DAYS"
            )
        return self

    @property
    def ai_enabled(self) -> bool:
        return self.ai_base_url is not None

    @property
    def review_ai_enabled(self) -> bool:
        return self.review_ai_base_url is not None

    @property
    def ai_model_list(self) -> list[str]:
        """The models a conversation may switch to; the default comes first."""
        if self.ai_model is None:
            return []
        extra = [m.strip() for m in (self.ai_models or "").split(",") if m.strip()]
        return list(dict.fromkeys([self.ai_model, *extra]))

    @property
    def ai_fast(self) -> str | None:
        return self.ai_fast_model or self.ai_model

    @property
    def kb_enabled(self) -> bool:
        return self.kb_url is not None

    @property
    def phoenix_enabled(self) -> bool:
        return self.phoenix_url is not None

    @property
    def kb_writes_enabled(self) -> bool:
        # Writing needs reading too: the guard reads before it writes.
        return self.kb_url is not None and self.kb_write_url is not None

    @property
    def stale_after(self) -> timedelta:
        return timedelta(seconds=self.stale_after_seconds)


@lru_cache
def get_settings() -> Settings:
    """The process-wide settings, built on first use.

    Cached so the environment is parsed once. Tests do not use this: they
    build their own ``Settings(...)`` and pass it to ``create_app``.
    """
    return Settings()
