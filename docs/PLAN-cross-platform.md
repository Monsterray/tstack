# Plan: cross-platform tstack

Fork of [t3dotgg/tstack](https://github.com/t3dotgg/tstack) at `11e37a7`
(upstream remote: `upstream`). Status: M1 and M2 are done on
`claude/forge-layer`, M3 on `claude/skill-texts` (audited). M4: the CI
workflow is written (ubuntu, windows, macos; Python 3.10 and 3.13); it goes
green once pushed. Both suites pass locally on Python 3.10, 3.12 and 3.14.
M5: live smoke tests ran on a GitHub and a self-hosted GitLab sandbox (GitLab
18.11, no runner, so checks were exercised with commit statuses; GitHub
auto-merge is not testable on a free private repo). The fixes landed.
M6: the skills are installed on the author's workstation and both branches
are merged into `main`. The `codex exec` route ran live (Codex desktop app's
bundled CLI on Windows); the `gemini` route is still unrun.
Deviations: `merge_state` stays in GitHub's words (`CLEAN`, `BEHIND`, `DIRTY`,
`BLOCKED`) with a separate `mergeability`; GitLab has no required checks, so all
jobs count; with no `--repo`, GitLab resolves the repo from the push remote.
M3 departures from the plan below: "PR" is kept and defined to cover MRs;
`routes` is empty by default; a repo config can only tighten `merge`; `merge`
has two values, `never` and `ask`; there is no shared scrub command (`file-pr`
and `leaving-pr-comments` give a generic text check instead, and a private
scrub is a personal setting); the `force_push` and
`issues` keys are dropped; a `gemini` CLI route is added; the local-llm route is
left for phase 2.
Known gap: a bare `-R owner/name` is always sent as github.com (or `$GH_HOST`); a user
logged in only to a GitHub Enterprise host must set `GH_HOST` or pass `HOST/OWNER/NAME`.

## Phases

1. **Cross-platform (this plan).** Every skill works on Windows, Linux and macOS,
   on GitHub and GitLab (including self-hosted GitLab), in Claude Code (CLI and
   desktop app), Codex and T3 Code.
2. **local-llm.** Cheap or free routes for review loops, council members and
   event triage, through the local-llm MCP server. Outline at the end.
3. **T3 Code, multi-model.** The user moves to T3 Code for `delegate_task` to
   other providers. Phase 1 keeps the T3 Code paths that upstream already has
   and does not break them.

## What is not portable today

| Area | Problem | Where |
|---|---|---|
| OS | `pr-wait` imports `fcntl` (no Windows). It also relies on the shebang, so on Windows it cannot run as `pr-wait ...`. | `babysit-pr/scripts/pr-wait:49,212` |
| OS | The state directory is `~/.local/state/pr-wait`, which is not a Windows convention. | `pr-wait:66` |
| Forge | Everything calls `gh`: PR view, checks, GraphQL threads, compare, rate limits. Nothing covers GitLab MRs, pipelines or discussions. | all skills, `pr-wait` |
| Forge | Comment formatting uses the GitHub `> [!NOTE]` callout. Whether GitLab renders it depends on the GitLab version. | `leaving-pr-comments` |
| Forge | The words PR, `gh pr create`, required checks, review threads, BEHIND/DIRTY and `--admin` are all GitHub terms. | all skills |
| Harness | Watching: T3 Code has `watch_pull_request`; Claude Code has the Monitor tool; the Claude desktop app also has its own PR monitor (Auto-fix, `/steward`). Two watchers on one PR double the API use and the wakeups. | `babysit-pr`, `full-send` |
| Harness | Other providers' models: `council` and `sol-loop` need GPT Sol and Gemini. Only T3 Code routes them today, and Claude Code has no route. | `council`, `sol-loop` |
| Policy | Personal settings live in each user's CLAUDE.md/AGENTS.md as prose. No skill can read "may I merge", "which models", "which tracker" in a fixed way. | README "Make them yours" |

## Design

### 1. One forge layer: `skills/_lib/forge.py`

A stdlib-only Python module (3.10+), the only place that calls `gh` or `glab`.
`pr-wait` and the helper commands use it; the skill texts call its commands
instead of raw `gh` lines.

- `detect(path)`: from the push remote, return the forge (github/gitlab), the
  host (github.com, or a self-hosted GitLab such as `gitlab.example.com`) and
  the slug. `glab` defaults to gitlab.com, so every glab call passes the
  detected host.
- Which repo: with `--repo HOST/SLUG`, exactly that. A bare `--repo SLUG` means
  `$GH_HOST` or github.com (the checkout's host only for a GitLab checkout or
  `--forge gitlab`). With no `--repo`, GitHub asks `gh repo view`, as the old
  pr-wait did: `$GH_REPO`, else the `gh repo set-default` remote, so a fork
  checkout watches the parent's PR. GitLab uses the push remote, because `glab`
  has no resolved default to ask. Every `gh` call gets the same host.
- One data model for a change request (PR/MR): number, state, head SHA, base,
  mergeability (`clean | behind | conflict | blocked`), required checks
  (`pass | fail | pending`), unresolved threads, new comments since a cursor,
  and the files that base commits touched since the head.
- GitHub uses GraphQL, with the REST fallbacks upstream already documents for
  rate limits. GitLab uses the `merge_requests/:iid`, `pipelines`,
  `discussions` and `notes` APIs; `detailed_merge_status` maps to mergeability.
- Commands: `forge.py view|checks|create|comment|resolve|compare|rate`, with
  JSON output and one event per line on stdout. The skills tell the agent to run
  `python3 <skill-dir>/../_lib/forge.py ...` by absolute path (`python` or
  `py -3` on Windows).

### 2. `pr-wait` port

- Keep the name and CLI, and add `pr-wait.py` so Windows can run
  `python pr-wait.py ...`. The `pr-wait` file stays as a shim that execs the
  `.py` file, for Unix users.
- Lock: `msvcrt.locking` on Windows, `fcntl.flock` elsewhere, behind one
  function. If the lock holder's pid is dead, the lock is stale and is taken.
- State: `$XDG_STATE_HOME/pr-wait` or `~/.local/state/pr-wait` on Unix, and
  `%LOCALAPPDATA%\pr-wait` on Windows.
- Events come from `forge.py`, so GitLab MRs get the same event lines and the
  same exit codes (0 ready, 1 needs you, 2 bad input).
- Bots: Greptile, CodeRabbit and Macroscope also run on GitLab. Match bot
  authors by username on both forges.

### 3. Skill texts

Each skill says "change request (PR on GitHub, MR on GitLab)" once and then
uses one neutral word. Changes per skill:

| Skill | Change |
|---|---|
| `babysit-pr` | A watcher table by harness: T3 Code uses `watch_pull_request`; the Claude Code desktop app uses the app's PR monitor when the PR is bound to it (never also `pr-wait`); the Claude Code CLI uses the Monitor tool with `pr-wait`; Codex runs `pr-wait` as one long command. Also GitLab rate limits, and "pipelines" next to "checks". |
| `file-pr` | `glab mr create` next to `gh pr create`. Link the issue that the change fixes (`Fixes #N` / `Closes #N`). Check for secrets and private hostnames by reading the text, with no shared scrub command. |
| `leaving-pr-comments` | Choose the callout format by forge and GitLab version. On older GitLab, fall back to a bold first line in a blockquote. Post and resolve threads through `forge.py`. |
| `modernize`, `takeover` | Rebase and force-with-lease work the same on both forges. The text moves to the neutral words and `forge.py view`. GitLab "rebase" from the MR page is not used. |
| `full-send`, `full-stop` | The merge gate reads `forge.py view` (mergeability, checks, threads). The skills read a merge policy from the config (below): `merge: never` makes `full-send` act as `full-stop`, and `babysit-pr` merges only when the user asked. The skills never use the GitLab "merge when pipeline succeeds" setting without the merge permission. |
| `council` | The members come from the config. Routes, in this order: T3 Code `delegate_task`; the `codex` CLI (`codex exec`) for OpenAI models; the `gemini` CLI for Google models; a native Claude subagent for Claude models; the local-llm court (phase 2). Upstream's rule stays: a missing member is reported, not replaced silently. |
| `sol-loop` | Becomes a general reviewer loop. The reviewer comes from the config (default GPT Sol, as upstream) and uses the same routes as `council`. The skill name and trigger stay. |

### 4. One config file instead of prose

`~/.config/tstack/config.toml` (Windows: `%APPDATA%\tstack\config.toml`), plus
an optional `.tstack.toml` in a repo that overrides it, except that a repo can
only make `merge` stricter. It is read with `tomllib` (Python 3.11+). Missing
keys mean upstream behavior.

```toml
merge = "ask"            # never | ask
[council]
members = ["claude-opus", "gpt-sol", "gemini-pro"]
[reviewer]
model = "gpt-sol"
[routes]                 # model -> how to reach it; empty by default
gpt-sol = "codex"        # t3 | codex | claude-subagent | gemini (local-llm: phase 2)
```

## Work plan

| # | Step | Who | Done when |
|---|---|---|---|
| M1 | `forge.py` with GitHub and GitLab backends, plus unit tests that run on recorded API fixtures (no network) | worker | tests pass on Windows and Linux |
| M2 | `pr-wait` port onto `forge.py` (lock, state dir, `.py` entry point) | worker | the same fixture events give the same lines and exit codes on both OSes |
| M3 | Skill text rewrites (table above) and the config reader | main session, then a reviewer pass | every skill names one route per harness and forge |
| M4 | CI: GitHub Actions matrix (ubuntu, windows, macos) runs the tests | worker | the matrix is green |
| M5 | Live smoke tests on sandbox repos: file, comment, watch, rebase, and the stop at the gate, on one GitHub and one GitLab sandbox | worker, with the user's OK for the sandboxes | each skill runs end to end once per forge |
| M6 | Install for this workstation: link `skills/*` into `~/.claude/skills`, add them to the portable package, and route `/steward` vs `babysit-pr` | main session | the skills load in Claude Code; no trigger collides |

M1 and M2 come first, because every skill change depends on `forge.py`. M3 can
start on the texts while M1 runs.

## Phase 2 outline: local-llm

- A `local-llm` route for `council` and `sol-loop` reviewers (local-llm
  `llm_court` and `llm_review_diff`, given the diff by path). It is a free extra
  member, not a replacement for a named flagship.
- `pr-wait` event triage: summarize long bot reviews locally before they reach
  the agent's context.
- A comment drafting check: the leak scrub and tone check run locally before
  posting.
- Measure: findings that the local reviewers raise and the agent confirms,
  against the cost the loop saves.

## Phase 3 outline: T3 Code

- Keep every `delegate_task`, `watch_pull_request` and `orchestrator_capabilities`
  path as upstream has it. The config `routes` table picks `t3` where it exists.
- Check each skill once in T3 Code after the move, with council members from
  three providers.

## Upstream

The fork tracks `upstream/main`. Rebase on it at each milestone, keeping our
changes in separate commits. Whether to offer forge.py and the Windows port
back to upstream as PRs is the user's decision. Upstream PRs need AI
disclosure.
