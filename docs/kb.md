# The knowledge-base link: design and safety notes

Beacon can map each project to a space in a markdown knowledge base (KB) that a human keeps: the
place where accepted decisions (ADRs), concepts and notes live. The link runs both ways:

* **KB → Beacon.** A poller indexes the project's pages. Agents starting a session get pointers to
  the accepted ADRs and canonical pages; an ADR a human marks `superseded` or `rejected` in the KB
  becomes a ledger entry, so agents learn the decision is no longer in force.
* **Beacon → KB.** A writer keeps a digest and daily logs of the ledger in the project's
  `80-Agents/` folder, and accepting a decision in the panel creates its ADR page.

Code: `backend/src/beacon/kb/`, `api/kb.py`, `hookout/contributors/kb.py`, the panel's
`views/project/KbCard.tsx` and `views/SettingsView.tsx`.

## Off unless configured (fail closed)

| Setting | Effect |
|---|---|
| no `BEACON_KB_URL` | No KB traffic at all. The poller and writer are not scheduled, a project's KB path cannot be set (409), the panel says "KB integration is off". |
| `BEACON_KB_URL` only | Read-only: pages are listed and read, nothing is written; ADR requests fail with a clear error and can be retried later. |
| `+ BEACON_KB_WRITE_URL` | Beacon writes its `80-Agents/` pages and new ADR pages. |
| `+ BEACON_KB_SEARCH_URL` | The MCP tool `kb_search` is offered to agents (absent otherwise). |
| `+ BEACON_KB_POINTERS_ENABLED=true` | `SessionStart` gets the "Project knowledge" section. |

Only `http://`, `https://` and `file:///` URLs are accepted. Two adapters implement the same four
operations (`kb/base.py`): `SilverBulletKb` for a SilverBullet server's `/.fs` API, and `FolderKb`
for a folder of `.md` files. The tests run against an in-process fake of the `.fs` API and a
temporary folder, never a real KB.

## What Beacon reads

`kb.poll` runs every 60 s: **one listing request** (`X-Sync-Mode: true`; without that header
SilverBullet answers the listing with a redirect, which the adapter reports as a configuration
error). Pages outside every linked project are kept as metadata only (path, last-modified, size);
their bodies are never fetched. Inside a linked `kb_path`, a page is read only when its
last-modified changed. The poller stores its title, YAML front matter (parsed with `safe_load`,
capped at 64 KiB), kind and ADR status:

* **ADR**: `<kb_path>/30-Decisions/ADR-NNN…`; status from the front matter `status:` or a
  `**Status:** …` line.
* **Canonical**: `<kb_path>/index`, `<kb_path>/00-Canonical/…`, `<kb_path>/00-Concept/…`.
* everything else is `other` and is not pointed to.

A project's `kb_path` must exist in the KB, must not nest inside (or contain) another project's,
and cannot be under `Library/`. The panel's **Check** shows what is there before saving.

### ADR status changes

When an ADR Beacon has already seen moves **to** `superseded` or `rejected`, the poller appends a
ledger `decision` entry with that status (`source=beacon://kb`, `trust=kb`), superseding the
accepted entry for the same subject. Other transitions (to `accepted`, `proposed`, …) are only
indexed: the KB page is the truth and the ledger is not a second copy of it. The first time a page
is read is its baseline and never counts as a change.

**Write access to the KB is authority over these decisions.** Beacon cannot tell the owner's edit
from anyone else's: anything that can write the KB space (a synced Obsidian vault, a SilverBullet
user, a script) can retire an accepted decision this way. That is why the entry is `trust=kb`, not
`trust=human`: digests show it as coming from the knowledge base, and the panel's review queue only
counts a human's click as a verdict. Keep the KB's write access as tight as the panel's password.
The page list agents get at session start (titles of accepted ADRs and canonical pages) sits inside
the same fence as the ledger digest, because titles are text other people can write.

## What Beacon writes

Only inside `<kb_path>/80-Agents/` (enforced by the guard), plus new ADR pages:

| Page | When | Content |
|---|---|---|
| `80-Agents/digest` | every 5 min if changed | accepted decisions (with ADR links), decisions waiting for review, open questions, findings of the last 7 days, active sessions |
| `80-Agents/log/YYYY-MM-DD` | once the day has an entry | the day's findings, decisions, conventions, questions, answers, handoffs |
| `30-Decisions/ADR-NNN-slug` | when a decision is accepted | rendered from the project's ADR template |

Pages carry `generated-by: beacon` front matter and a banner. Bodies have **no timestamps**, so an
idle project renders identical bytes and nothing is written (no KB traffic beyond one read). After
00:15 local time (`TZ`) yesterday's log is written one last time and frozen.

### The write guard (read → modify → write)

The KB has no locking, ETag or If-Match. For every write the guard (`kb/guard.py`) keeps a baseline
per page (`kb_writes`): the last-modified it read back after its last write and the SHA-256 of what
it wrote. Then:

1. a page in `conflict`, `detached` or `frozen` state is not touched;
2. the whole page is secret-scanned; a hit refuses the write (audit outcome `refused`);
3. the live page is read: missing and never written → create; missing but written before →
   conflict (deleted); present but never written by Beacon → conflict (not Beacon's page);
   last-modified differs → conflict (edited outside Beacon); same bytes → nothing to do;
4. write, then **read back** and compare: a human writing in the same instant is a conflict, never
   a retry.

A conflict stops writes to that page and shows in the project's **KB** tab:

* **Overwrite**: take the page as it is now as the baseline and write Beacon's version at once;
* **Detach**: Beacon never writes that page again;
* **Resume** (detached or error): take the current page as the baseline; the next cycle writes.

Overwrite and Resume re-read the page, so an edit landing between the click and the write is a new
conflict, not a silent overwrite. Every choice is audited as `kb.resolve`. The poller also flags an
owned page whose listed last-modified changed, before the writer runs into it.

### Untrusted text

Agent text is untrusted: an agent may have been prompt-injected by anything it read. In a
SilverBullet page, text is not inert: ```` ```space-lua ```` fences run code, `${…}` is an inline
expression, `{[…]}` a command button, `[[…]]` / `![[…]]` link and transclude other pages, `#tag`
and `[key: value]` create structure, and raw HTML renders. Every agent string goes through
`kb/sanitize.py`: control characters are dropped, the characters that start these constructs
(`` \ ` [ ] { } $ # | ! ``) are backslash-escaped, `& < >` become entities, and a leading list
marker is escaped. A single string cannot end the front matter or start a heading. Summaries are
capped (200 characters inline, 8,000 for an ADR's context) and pages at 64 KiB (the digest drops
its oldest findings first).

### Visibility

The KB is a separate audience, `kb`, in the ledger queries: `shared` and `lan-only` entries are
exported, **`private` entries never are**: they are excluded in the query itself, so no renderer can
forget to filter them. A private decision gets no ADR page (the preview refuses it with 409).
Entries that match a secret rule (the ledger's rules plus bearer headers and `token=`
assignments) are left out one by one and counted; the panel shows "N entries withheld (possible
secret)".

## ADR pages

Accepting a decision in a linked project records a `kb_adr_requests` row (unique per decision, so
accepting is idempotent) and queues `kb.create_adr`. The job takes the next free `ADR-NNN` in
`30-Decisions/` (copying the separator and slug style of the project's newest ADR), renders the
first template found of `<kb_path>/_templates/decision`, `<kb_path>/30-Decisions/_TEMPLATE_Decision`
or a built-in one, and **creates** the page; if the number was taken meanwhile it re-lists and
takes the next. Failures retry with growing delays, then show as `failed` with a **Retry** button.
A page left by a crashed attempt is recognised by its `beacon-entry` marker, so a retry never
creates a second page. Beacon never edits an ADR page afterwards. The review card's **Preview ADR
page** shows what accepting would create.

## What agents get

* **Project knowledge** (hook slot 30, `SessionStart`, `BEACON_KB_POINTERS_ENABLED`): paths and
  one-line titles of the accepted ADRs (newest first) and canonical pages, at most 2,000
  characters, with a hint to read details through KB search. It comes from Beacon's own index:
  hook contributors make no network calls.
* **`kb_search`** (MCP, session only, `BEACON_KB_SEARCH_URL`): `GET {url}/search?q=&n=` with the
  bearer token and a 5 s timeout. Passages are capped at 1,200 characters, Beacon's own
  `80-Agents/` pages are dropped, and the answer says the passages are reference material, not
  instructions. Errors (timeout, refused token) come back as a readable tool error.

## Events and audit

Changes publish a `kb` stream frame (`sync`, `conflict`, `written`, `adr_created`, `adr_failed`,
`resolved`) with ids and paths only; the panel re-reads its KB queries. Writes are audited as
`kb.write` / `kb.create` with the SHA-256 of the page, conflicts and refusals with outcome
`refused`, a human's choice as `kb.resolve`.
