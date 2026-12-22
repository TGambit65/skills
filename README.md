# Cole's AI Skills

> **This is TGambit65's fork of [coleam00/skills](https://github.com/coleam00/skills).** Every command on this page
> installs this fork, not the original. It carries all of upstream through plugin 1.13.1, plus an adversarial review of
> every skill it had at plugin 1.5 ([record](docs/adversarial-review.md)), hardened hooks with a regression corpus, a cross-skill
> contract checker, and the `second-brain-fix` skill. The skills and the words below are Cole Medin's unless a commit
> says otherwise; the license is his MIT license, unchanged.

The skills I actually use to build software with coding agents. Straight out of my `.claude/skills/` folder.

## What this is

A skill is a folder with a `SKILL.md` in it: a name, a description of when to use it, and the procedure the agent
should follow. Your agent loads the description at startup and pulls in the full skill only when the work matches.
That's the whole idea, and it's why skills scale where a 2,000-line `CLAUDE.md` doesn't.

These skills build on the AI Layer from my [Agentic Coding course](https://dynamous.ai). They're built around one
loop I run on nearly every ticket:

**prime → plan → implement → validate → review → commit → PR**

Around that loop sit the pieces that feed it (PRD, architecture, epic slicing), the pieces that run it in parallel
(worktrees), and the meta-skills that let you build more of your own AI Layer (rules, hooks, skills, opportunity
scans).

Nothing here is a framework. Each skill is a plain markdown file you can read in two minutes, disagree with, and
edit. That's the point: read them, take the ones that fit how you work, rewrite the rest.

## Bring them in

### As a Claude Code plugin (easiest, stays updated)

Run these two commands inside Claude Code:

```
/plugin marketplace add TGambit65/skills
/plugin install skills@tgambit65
```

That's it. All 42 skills, managed and read-only. To pick up a new version, refresh the marketplace and then update
the plugin from a terminal, and restart Claude Code: refreshing the marketplace alone leaves the installed copy as it
was.

```
claude plugin marketplace update tgambit65
claude plugin update skills@tgambit65
```

If you added this fork before plugin 1.11.2, Claude Code has it registered under the old marketplace name, `cole-medin`,
and the two commands above cannot find it. Replace that registration once, then restart Claude Code. Removing a
marketplace also uninstalls the plugins that came from it, so the last command puts `skills` back:

```
claude plugin marketplace remove cole-medin
claude plugin marketplace add TGambit65/skills
claude plugin install skills@tgambit65
```

Plugin skills are namespaced, so you invoke them as `/skills:piv-implement`.

Only the descriptions stay in context; the bodies load only when a skill fires. `claude plugin details skills`
reports the always-on cost with a per-skill breakdown, and `python3 tools/check_contracts.py --tokens` gives a
quicker estimate from the descriptions alone. Disable the plugin
any time with `/plugin`.

Plugin skills are read-only, so configure the one template, `piv-validate`, in your project rather than in the
skill: see [Make them yours](#make-them-yours).

> **If that first command fails with `Permission denied (publickey)`:** the `owner/repo` shorthand prefers SSH,
> and your SSH key isn't authenticating to GitHub. Recent Claude Code versions detect that and fall back to HTTPS
> on their own. If yours doesn't, pass the HTTPS URL directly, which needs no key:
>
> ```
> /plugin marketplace add https://github.com/TGambit65/skills.git
> ```
>
> Setting `CLAUDE_CODE_PLUGIN_PREFER_HTTPS=1` in your environment makes the shorthand use HTTPS permanently.

### As editable files, in any agent

```bash
npx skills add TGambit65/skills                             # everything
npx skills add TGambit65/skills --list                      # see what's here first
npx skills add TGambit65/skills --skill piv-plan-implementation piv-implement piv-validate
```

Add `-g` to install globally (`~/.claude/skills/`) instead of into the current project. This route writes real
files into your repo, so you can edit them, which is what I'd actually recommend once you know which ones you keep
reaching for.

### Or just clone and copy

They're only markdown files:

```bash
git clone https://github.com/TGambit65/skills.git
cp -r skills/.claude/skills/piv-implement your-project/.claude/skills/
```

### Or ask your agent

This works fine too:

> Clone https://github.com/TGambit65/skills, look at the skills in `.claude/skills/`, and copy the ones
> that fit this project into my `.claude/skills/` folder. Tell me which ones you picked and why.

For the last two, restart your session (or run `/skills`) and they'll show up.

## The skills

**Prime: load the right context, and only that**

| Skill | What it does |
|---|---|
| `prime-codebase` | Orients the agent in a codebase before planning or implementing |
| `prime-backend` | Same, scoped to API routes, services, and the data layer |
| `prime-frontend` | Same, scoped to components, routing, state, and styling |

**Plan: intent before implementation**

| Skill | What it does |
|---|---|
| `plan-create-prd` | Interviews you into a problem-first PRD. Intent, never engineering decisions |
| `one-problem-prd` | Focuses the next release on ONE problem for ONE user, with how you'll measure success in production, at the top of the PRD. Starts from a brain dump, an existing app, or a PRD that needs priorities. Everything else goes under Later |
| `plan-architecture` | A working session on *how* to build it: stack, data shape, trade-offs, risks |
| `plan-with-priorities` | Elicits what matters before recommending options, with small spikes and explicit tradeoffs |
| `piv-slice-epic` | Slices an epic plus its architecture into PIV-sized tickets with a dependency graph |
| `plan-create-stories` | Turns a simple PRD (no architecture doc) into a flat backlog in Jira, GitHub or a local file; with an architecture doc, use `piv-slice-epic` |

**The PIV loop: plan, implement, validate**

| Skill | What it does |
|---|---|
| `piv-plan-implementation` | Deep codebase analysis plus research into a one-pass-ready implementation plan |
| `piv-implement` | Executes that plan task-by-task, validating at every step |
| `piv-validate` | Runs the project's full suite and returns one PASS/FAIL verdict |
| `piv-review-changes` | Pre-commit technical review of what changed |
| `piv-fix-review-findings` | Triages review findings. You decide what gets fixed now vs deferred |
| `piv-commit` | One atomic, conventionally-tagged commit |
| `piv-create-pr` | Pushes the branch and opens the PR with a real body |
| `piv-review-pr` | The agentic gate on an open PR: fresh eyes, severity-ranked, posted to GitHub |
| `piv-run-full-loop` | Chains the core loop end-to-end from a single feature description |

**Issues: diagnose before you fix**

| Skill | What it does |
|---|---|
| `piv-investigate-issue` | Parallel investigation of a GitHub issue into an evidence-backed RCA |
| `piv-implement-issue` | Implements the fix from that RCA, with regression tests |

**Parallel work**

| Skill | What it does |
|---|---|
| `worktree-create` | Spins up N git worktrees, each configured, installed, and health-checked |
| `worktree-merge` | Integrates those branches through one safe integration branch. Local solo use only; it bypasses the PR gate |

**Build your own AI Layer: the meta-skills**

| Skill | What it does |
|---|---|
| `rules-create-global` | Derives a lean root `CLAUDE.md` / `AGENTS.md` from your codebase or your specs. The customizable `/init` |
| `rules-check-drift` | Checks whether your rules file is still *true* after recent changes |
| `ablate-ai-layer` | Tests whether your rules still earn their place: strips them, reruns the same task, diffs the two |
| `skills-create` | Authors a new skill, or refactors a fat one into `SKILL.md` plus `references/` |
| `hooks-create` | Turns "never let the agent touch my migrations" into a working hook, wired into settings |
| `opportunity-scan` | Reads how you actually work and recommends what to encode next |
| `system-execution-report` | Reflects on a just-finished implementation: what diverged from the plan |
| `system-evolution-review` | Finds the bugs in your *process*, not your code |
| `second-brain-audit` | Finds facts in your notes that quietly stopped being true, and restructures so they stop |
| `second-brain-fix` | Works through an audit's findings in batches, behind a backup gate, and updates the findings file as it goes |
| `second-brain-prd` | Turns a filled-out requirements template into a phased TypeScript build plan for your own AI second brain: memory, hooks, search, integrations, skills, heartbeat, chat, security, deployment |

**Autonomy: hand the whole loop over**

| Skill | What it does |
|---|---|
| `build-dark-factory` | Takes a PRD and builds a repo around it that ships validated code with nobody at the keyboard. All five components, in construction order, plus a deterministic audit of what you built. It encodes the AI coding process you already run rather than replacing it, and it deliberately does not write the PRD: bring one, or make one with `plan-create-prd` first. The runner it builds is bash (Git Bash on Windows); default autonomy is level 2, auto-merge is an explicit opt-in |

**Keeping up: a signal engine**

| Skill | What it does |
|---|---|
| `build-signal-engine` | Interviews you about what you need to keep up with, what you missed last month and where it showed up, then builds a system from scratch that reads every source you care about (changelogs, communities, feeds, videos), makes a quick decision on every item, and hands an LLM only what survives for one daily digest. Built a stage at a time into your repo, each proven on real data |

**Security: what your agent runs**

| Skill | What it does |
|---|---|
| `agent-config-audit` | Read-only audit of everything a repo's agent config can run on its own: Claude Code hooks and helpers, MCP servers, Codex, Cursor and Gemini CLI config, VS Code folder-open tasks, allow rules, auto-approval and plugin sources. Also checks dependencies (missing lockfiles, known-poisoned releases, code-running `.pth` files), secrets saved in `settings.local.json` or pasted into stored Claude Code and Codex conversations, and known-bad editor extensions. Flags downloads piped to a shell, encoded commands, `ANTHROPIC_BASE_URL` overrides, unpinned MCP packages and secrets in config, explains each in plain words with the fix, and never prints a secret. Point it at a repo before you open it, or at your whole code folder |

**Evals: measure the experience, not just the reply**

| Skill | What it does |
|---|---|
| `agent-experience` | Reads every whole conversation your agent had and sorts each into confirmed success, success with a grind, or failure, by what the user wanted and by agent version. Claude labels, a script counts. Works with any eval or tracing platform (a Langfuse exporter is included). The first run sets it up for your agent and rewrites the skill; `examples/northbound-gear/` shows a finished one |

**Tools**

| Skill | What it does |
|---|---|
| `agent-browser` | Browser automation for the agent: navigate, fill, click, screenshot, extract |
| `ast-grep` | Structural code search by AST pattern instead of text |
| `drive-screen` | Real desktop control: focus a window, type, paste, click, screenshot. Windows, macOS, Linux |
| `edit-video` | Edits talking-head footage into a finished video the agent verifies without watching: tight cuts placed with forced alignment, pauses and slips removed, punch-ins and split edits, scene-change transitions, captions, HyperFrames B-roll, inserted segments, and a loudness-normalised, sync-checked export. Run `doctor.py` first |
| `setup-ai-tutor` | Stands up the course's sample project. Sample-specific, so adapt it or delete it |

## Using these with other agents

Skills are just markdown. There is no Claude-specific runtime here, so most of this works anywhere a coding agent
can read files.

The `npx skills` CLI installs to 75+ agents (Codex, Cursor, Copilot, Cline, Windsurf, OpenCode, Continue and the
rest) into whatever directory each one expects:

```bash
npx skills add TGambit65/skills -a codex
npx skills add TGambit65/skills -a cursor -a claude-code
```

If your agent has no skills mechanism at all, the fallback is boring and effective: keep the folder in your repo
and point at it from `AGENTS.md` (or the equivalent), telling the agent to read the matching `SKILL.md` before
starting that kind of work.

Two things to adjust when you port them:

- **Slash-command syntax.** Skills that reference each other by name (`/piv-validate`) assume Claude Code's
  invocation. Elsewhere, say "use the piv-validate skill" instead.
- **`allowed-tools` frontmatter.** A few skills declare it. Other agents ignore the field harmlessly.

## Hooks

Skills are the *procedural* half of an AI Layer, the things the agent reaches for. `hooks/` is the other half:
deterministic code that fires on a lifecycle event whether the model remembers or not.

> A rule *asks* the agent to behave. A hook **guarantees** it.

Six copy-in hooks live in [`hooks/`](hooks/) with their own README: refuse the routes to your secrets a
deny-list can see (and say plainly which ones it cannot), refuse `rm -rf` and the other irreversible deletes,
enforce declared file coupling, log every tool call, inject today's git state at session start, refuse to let
the agent finish while the tests are red, and ping you when it does finish. A corpus of several hundred cases
(`hooks/_test_hooks.py`) proves each one still does what it says.

```bash
mkdir -p .claude/hooks
cp hooks/*.py .claude/hooks/
cp hooks/settings.json.example .claude/settings.json   # or merge the "hooks" block
```

Unlike a skill, **a hook does something the moment it exists** - so read them before you wire them, set
`TEST_COMMAND` in the stop hook (the env var wins over the constant), and check both directions (exit 0 on
green, exit 2 on red) before you trust it. The secrets hook is a speed bump; the wall is Claude Code's own
`permissions.deny` and the sandbox, and `hooks/settings.json.example` ships both side by side.
[`hooks/README.md`](hooks/README.md) covers the seven failure modes that waste an afternoon, the venv trap chief
among them.

To build one of your own without writing Python, describe it to the `hooks-create` skill.

## Make them yours

Two things deliberately ship as templates and expect an edit before first use:

- **`piv-validate`** needs your project's real test, type-check and lint commands. Put them in a `## validate`
  section of `.claude/references/conventions.md`, one per line (``- tests: `uv run pytest` ``), which works for
  every install route including the plugin. A copy installed as files can edit the skill's command list instead.
  With neither, it falls back to commands your `CLAUDE.md` or `AGENTS.md` states verbatim, and otherwise reports
  every check `NOT RUN` rather than guess, which stops `piv-run-full-loop` before it commits.
- **`piv-commit`** and **`piv-create-pr`** read the same `.claude/references/conventions.md`, the first its
  `## commit` section and the second its `## pr` section. Create one and they'll follow your conventions instead
  of guessing.

`piv-review-pr` will hand its deep pass to a `code-reviewer` subagent if you have one in `.claude/agents/`. Without
it, the skill still works, it just does the review inline.

**Installed as files, the skills bring their own scripts.** Several ship Python and shell under
`.claude/skills/*/scripts/`, and a project-wide lint picks them up: in a test install, `ruff check .` reported 234
findings, all in skill scripts, and `piv-validate` failed before it judged a line of the project's code. Exclude
the folder from your linters (`extend-exclude = [".claude"]` under `[tool.ruff]`, `.claude/` in `.eslintignore`,
and so on). The plugin install keeps them out of your repo, so it has no such problem.

Everything else runs as-is. But read them anyway. A skill you haven't read is just a longer prompt you don't
control.

## Running the loop unattended

`piv-run-full-loop` is built to run with nobody watching, for example `claude -p "/piv-run-full-loop <feature>"`.
Two things in Claude Code decide whether it runs end to end. Both were found by running it headless against a
real project, on Claude Code 2.1.310.

**The plans, reports and reviews live in `.claude/`, and Claude Code protects that folder.** Eleven skills read or
write there (`.claude/plans/`, `.claude/reports/`, `.claude/code-reviews/` and others). Interactively you are asked on
the first write, and can allow edits to the project's `.claude` folder for the session. Headless, in the `default`
and `acceptEdits` modes, the write is refused, and an allow rule does not change that: neither
`Write(.claude/plans/**)` in `--allowedTools` nor `Edit(.claude/**)` in a settings file pre-approves a protected
path. The loop then stops at step 2 with its plan unsaved. Run it with `--permission-mode auto`, where Claude Code's
classifier reviews each protected write, or with `bypassPermissions` only inside an isolated, throwaway container.
See [Claude Code's protected paths](https://code.claude.com/docs/en/permission-modes#protected-paths).

**The `prime-*` skills run git commands as they load.** Those commands go through the same permission check as any
other, so under a scoped allowlist the skill fails to load until they are on it:
`Bash(git ls-files:*)`, `Bash(git ls-tree:*)`, `Bash(git log:*)` and `Bash(git status:*)`. The `wc`, `cut`,
`sort` and `head` they pipe into are read-only and need no rule.

```bash
claude -p "/piv-run-full-loop <feature description>" \
  --permission-mode auto \
  --allowedTools "Read,Glob,Grep,Edit,Write,Skill,Agent,Bash(git ls-files:*),Bash(git ls-tree:*),Bash(git log:*),Bash(git status:*),Bash(git diff:*),Bash(git add:*),Bash(git commit:*),Bash(<your test, type-check and lint commands>)" \
  --max-budget-usd 10
```

The loop ends at a local commit on a feature branch. It never pushes.

## Checks

Every contract between skills is mechanical, and every bundled script has a test:

```bash
python3 tools/test_all.py          # contract checker + every bundled test suite + the hooks corpus
python3 tools/check_contracts.py   # just the cross-skill contracts (paths, sections, names, README, manifests)
```

`check_contracts.py` fails when a skill reads a path or section another skill no longer writes, hardcodes a
`.claude/skills/...` path (which does not exist under a plugin install), runs a load-time command with an unfilled
placeholder, or ships a report template with the result already typed in. Run it before sending a change.

CI runs the same `tools/test_all.py` on Python 3.9 and 3.13 for every pull request and every push to `main`
([`.github/workflows/checks.yml`](.github/workflows/checks.yml)). On pull requests it also runs
`tools/check_version_bump.py`, which fails when anything the plugin ships (`.claude/skills/` or `.claude-plugin/`)
changed but the plugin version did not go up: an installed plugin only updates when its version changes. Bump
`version` in both `.claude-plugin/plugin.json` and `.claude-plugin/marketplace.json`, and run the check locally with
`python3 tools/check_version_bump.py origin/main`.

## License

MIT, see [LICENSE](LICENSE). Take them, fork them, rewrite them.
