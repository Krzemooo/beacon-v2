# Tool Entry Points → `.ai/`

`.ai/` is the canonical, vendor-neutral home of AI context. Tool-specific locations are **symlinks**
into it; never duplicate content and never edit through the legacy path.

| Tool path | Target |
|---|---|
| `CLAUDE.md` | stays at the repo root (read by Claude Code); keep it short and point to `.ai/` |
| `.claude/agents` | `../.ai/agents` |
| `.claude/commands` | `../.ai/commands` |
| `.claude/skills` | `../.ai/skills` |
| `.claude/rules` | `../.ai/rules` (rules with `paths:` front matter load only for matching files) |
| `.claude/settings.json` | `../.ai/settings/claude.settings.json` |
| `.claude/settings.local.json`, `.claude/worktrees/` | local, git-ignored |

Hook scripts live in `.ai/hooks/` and are referenced from the settings file through
`"$CLAUDE_PROJECT_DIR"/.ai/hooks/<name>.sh` (quoted, so a checkout path with spaces still works).

Only Claude Code is wired up. Rules, skills and context are plain Markdown that any assistant can
be pointed at; the front matter of `agents/` and `commands/`, the hook wiring and
`settings/claude.settings.json` are Claude Code formats. A second tool gets its own row above and a
symlink or a one-line pointer file, never a copy.

Recreate the links:

```bash
mkdir -p .claude
ln -sfn ../.ai/agents   .claude/agents
ln -sfn ../.ai/commands .claude/commands
ln -sfn ../.ai/skills   .claude/skills
ln -sfn ../.ai/rules    .claude/rules
ln -sfn ../.ai/settings/claude.settings.json .claude/settings.json
```
