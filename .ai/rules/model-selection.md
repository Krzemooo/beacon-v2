# Model selection — pick the model per task, not per agent type

A subagent definition in `agents/` only sets a *default*. The delegating assistant chooses the model
(and the effort) for **each task** from how hard that task is. Two tasks given to the same agent
can need different models: renaming a symbol in one file and untangling a race in the job queue are
not the same job.

Source of the figures: Anthropic's model overview and "Choosing the right model" pages (checked
2026-11; re-check when a new model ships). Prices are USD per million input / output tokens.

## Fable runs only when the owner asks

Fable is the most expensive tier and has its own weekly limit on the owner's plan, so it is **opt-in**:

- Use Fable for a task only when the owner has asked for Fable for it, by name, in the conversation.
  Without such a request, pick the model from the other three tiers by the rules below.
- Never choose Fable on your own judgement: not for an audit, not as an escalation, not for a hard
  bug, and not because a front matter default or an earlier session used it.
- When Opus at its highest effort falls short, say so and offer Fable; wait for the owner's yes.
- A request covers the task it was made for, not the rest of the session. Agents started under a
  Fable request start their own helpers on the other tiers unless the owner's request says
  otherwise.

## The four tiers

| Tier | Model id | Price | Use for | Do not use for |
|---|---|---|---|---|
| **Haiku** | `claude-haiku-5-5` | 0.10 / 0.50 (higher above 100k tokens of prompt) | Mechanical, well-specified, short work: collect or grep facts, summarise a file, rename, regenerate the schema and types, update docs to match code, fill in a table, classify or route, format. The instruction names the files and the expected result | Anything that needs a design decision, a hidden-cause bug hunt, or reading many files at once (keep prompts well under 100k tokens) |
| **Sonnet** | `claude-sonnet-5-5` | 2 / 10 | Scoped implementation from an approved plan, writing tests for specified behaviour, an Alembic migration for a finished model change, review of a small diff, routine refactors with tests already pinning behaviour | Concurrency, auth or data-visibility design; problems where the cause is unknown |
| **Opus** | `claude-opus-5-5` | 4 / 20 | The default for design-bearing work: security review, race and transaction hunts, cross-module refactors, debugging with an unknown cause, reviewing a non-trivial PR, planning | Work that is purely mechanical (a cheaper tier does it as well) |
| **Fable** | `claude-fable-5-2` | 8 / 40 | **Only when the owner asks for it** (see above). Suited to very complex logic, long-horizon work across many modules, proofs that an invariant holds in every interleaving, hours-long autonomous runs | Anything started without the owner's request; security work that quotes exploit detail (see limits); anything Opus can do; routine tasks |

Cost ratio for planning: Haiku 1 : Sonnet 20 : Opus 40 : Fable 80 on input price. Fable and Opus 5.5
always think (adaptive thinking cannot be switched off); Haiku and Sonnet think adaptively.

## Choosing

1. **Start at the cheapest tier whose description fits** the task as written. If the task cannot be
   written as "do exactly this in these files", it is not Haiku work.
2. **Raise effort before raising the model.** Effort (`low` → `max`) is the cheaper lever: try the
   next effort level on the same model first (Anthropic's own advice). Defaults: Haiku `medium`,
   Sonnet `high`, Opus `medium` (use `high` for review and debugging), Fable `high`.
3. **Escalate on evidence, one tier at a time, up to Opus.** A failed verification, a contradictory
   result or an agent that says it is unsure means: re-run on the next tier with what was learned.
   Never re-run the same prompt on the same model hoping for a different answer. Past Opus the
   next step is a question to the owner (Fable), not a spawn.
4. **Judge by the hardest part of the task**, not the average. A migration is Sonnet work, but one
   that must backfill data without a lock window is Opus work.
5. **Reviewers of risky changes are not downgraded to save money.** Security-relevant review
   (auth, tokens, ingest, KB visibility, AI actions) starts at Opus; so does the final review of a
   concurrency change.
6. **Independent verification uses the same or a stronger tier** than the work it checks, never a
   weaker one.

## Typical assignments in this repo

| Task | Tier |
|---|---|
| Regenerate OpenAPI schema and TS types, fix a typo, sync docs with code, list call sites of a symbol | Haiku |
| Write tests for behaviour described in a plan; migration for a finished model edit; implement an approved plan in named files; `frontend-reviewer` on a panel change | Sonnet |
| `security-reviewer`, `logic-reviewer`, `python-reviewer` on a real change; designing the fix for a race; anything under `ledger/`, `kb/`, `auth/` where visibility or trust is decided | Opus |
| Whole-repo `/audit` merge and re-verification of CRITICAL/HIGH findings; a state-machine invariant spanning executor, worker sweep and board; a bug nobody has reproduced | Opus at `high`/`max`; if that falls short, offer Fable to the owner |

## Limits to know when the owner asks for Fable

- **Safety classifier.** Fable (and Mythos) requests can be refused by a safety classifier (cyber
  content is the obvious trigger). Write security tasks as "find and fix" in behavioural terms, not as
  exploit construction, and expect to fall back to Opus when a request is blocked.
- **Data retention.** Fable requires 30-day retention and is not available under legacy zero data
  retention. Do not use it for anything that must not be retained. The repository's code is public;
  never hand any model `.env` or deployment data, whichever tier.
- **API quirks** (only if code ever calls the Claude API directly): forced tool use
  (`tool_choice` of type `any` or `tool`) returns a 400 on Fable, and `temperature`, `top_p`,
  `top_k` must be omitted.
- **Latency** is moderate for Opus and Fable, fast for Sonnet, lowest for Haiku: do not put a Fable
  agent on the critical path of something the user is waiting for unless it is the point.

## Applying it

- **omp:** the `task` tool takes `model` per `tasks[]` item as `provider/model-id[:effort]`, e.g.
  `anthropic/claude-haiku-5-5:medium`. Allowed ids are listed in the `task.perCallModelAllow`
  setting and must be named by a chat role in the global `modelRoles` (`smol` = Haiku, `slow` = Opus,
  `fable` = Fable). That is configuration of the machine, not of this repository.
  `omp` only allows Fable because the role and the allow-list exist; the rule above decides when
  it is used.
- **Claude Code:** pass `model` on the Agent call (`haiku`, `sonnet`, `opus` or a full model id)
  to override the agent's front matter default.
- **Front matter defaults** in `agents/*.md` are the usual tier for that role, not a limit:
  implementers, the test writer, the test auditor and the panel reviewer Sonnet; the security,
  logic and Python reviewers Opus. Override per task in either direction, within rules 5 and 6.
- State the choice in one line when delegating ("Opus: unknown-cause race"), so the owner can
  correct it.
