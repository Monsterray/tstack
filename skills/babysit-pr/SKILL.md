---
name: babysit-pr
description: Monitor a pull request through review and CI. Use when the user asks to monitor, watch, or babysit a PR.
---

# Babysit PR

Many repos have AI review bots. They're helpful, even if they are not always
right.

"PR" here also means a GitLab merge request (MR), and "checks" means GitLab
pipeline jobs. Read a PR with `python3 <skill-dir>/../_lib/forge.py view <pr>`,
where `<skill-dir>` is the directory of this SKILL.md (use the absolute path).
On Windows, write `python` (or `py -3`) for `python3`. It works on GitHub and
GitLab. Add `--repo [HOST/]owner/name` when the checkout does not say which
repo, for example `gitlab.example.com/group/project`.

## Waiting

Never write your own watcher, polling loop, or `sleep` loop. Use one watcher
per PR, the one for your harness. Never run two on the same PR. Every watcher
on an account shares one rate limit.

| Harness | Watcher |
|---|---|
| T3 Code | `watch_pull_request` |
| Claude Code desktop app | The app's own PR monitor, when the PR is bound to it. Never also run `pr-wait`. |
| Claude Code CLI | `pr-wait`, run with the Monitor tool |
| Codex, anything else | `pr-wait`, run as one long command |

If the harness's own watcher cannot read an MR, hand the watch to `pr-wait`
instead of running both.

### In T3 Code: `watch_pull_request`

Handle the existing checks and comments first. Then call
`watch_pull_request` and end your turn. T3 Code wakes you with a message when
a check fails, the required checks pass, someone comments or reviews, or the
branch conflicts.

- **Only the thread that owns the PR watches it.** If you are a delegated
  child task (a reviewer, a Sol round, any `delegate_task` child), never call
  `watch_pull_request`. The parent owns the PR. Do not watch PRs you are not
  working on.
- **A wake is news, not a merge decision.** Check the merge gate yourself.
- **Unwatch when you hand off.** A watched thread stays in Working and out of
  the user's inbox. When you stop (ready, blocked, or asking the user a question),
  call `unwatch_pull_request` first. A merge or close ends the watch on its
  own.
- **"Stopped watching, could not read it"** usually means the rate limit
  is used up. Run `python3 <skill-dir>/../_lib/forge.py rate` before you
  watch again. If `remaining` is near 0, wait for `reset` with one background
  command, then watch again. Never watch again in a tight loop.

### With `pr-wait`

Wait with `scripts/pr-wait.py` from this skill's directory (use its absolute
path). It runs the same on Windows, Linux, and macOS. On Unix, `scripts/pr-wait`
is a shim for it.

```bash
python3 <skill-dir>/scripts/pr-wait.py <pr> [--repo [HOST/]owner/name] \
  [--until ready|green|any-change]
```

It prints one line per real event. It exits 0 when the `--until` condition is
met or the PR merges, 1 when it needs you (a required check failed, conflicts,
unresolved threads, PR closed), and 2 on bad input.

- `ready` (default): required checks green, Greptile or Macroscope reviewed the
  head, and no unresolved threads. Use this to babysit.
- `green`: required checks only (on GitLab, every pipeline job and commit
  status, because GitLab has no required checks). Use it when the repo has no
  Greptile or Macroscope.
- On a PR with no CI, `green` and `ready` exit 1 after 10 minutes; use
  `any-change` there.
- `any-change`: exit on the first event.

In the Claude Code CLI, run it with the Monitor tool (`timeout_ms: 3600000`),
so each line wakes you. In Codex, or without a monitor, run it as one long
command. It ends on its own.

Start it again after you push, after you handle an exit 1, and after a resume.
It remembers what it already reported, so nothing that arrived in between is
lost. If it says another pid already watches the PR, do not start a second one.
Kill the old one only if its events do not reach you.

With either watcher: when an event needs no action, end your turn without a
message. Never post or say "still waiting".

## Rate limits

On GitHub, `gh pr create`, `gh pr view`, and `gh pr checks` use GraphQL. When
GraphQL is used up, the REST limit is separate and usually still has room. Use
`gh api repos/<owner>/<repo>/pulls/<n>` to read a PR, and
`gh api repos/<owner>/<repo>/commits/<sha>/check-runs` for checks.

GitLab answers a used-up limit with HTTP 429. Read the reset time from
`forge.py rate`, wait for it with one background command, and read the MR again.
Self-hosted GitLab may have no limit at all.

## Reviews

Only act on checks and comments newer than the latest push. Verify every bot
finding against the source before changing code. Fix real findings and CI
failures, distinguish repository failures from infrastructure flakes, and reply
with a written reason when dismissing false positives.

If the repo has `.macroscope/check-run-agents/*.md`, read those rules before you
reply to a Macroscope finding. Its findings cite them.

CodeRabbit is advisory. Treat its findings like any other finding, but never
wait for it and never hold a merge for it.

If a review bot leaves feedback you believe is not worth addressing, reply with
a written reason and resolve the comment. Use the `leaving-pr-comments` skill
for every comment posted on the user's behalf.

Screenshots and videos help as well, when you have a way to upload them.

Keep the PR at the size the user's goal needs. Review loops tend to grow a
PR one cheap-looking fix at a time. Fix real bugs in the intended case.
Decline the rest with a written reason, and list them as follow-ups:
unneeded tests, guards for edge cases that do not matter, extra integration
or compatibility, and small performance costs. Prefer the fix that deletes or
narrows code.

## Base branch and merging

Keep an eye on changes to `main` and rebase when needed. `pr-wait` reports when
new base commits touch this PR's files, and when the PR becomes BEHIND or DIRTY.
`watch_pull_request` and the desktop app monitor may report conflicts only, so
check for BEHIND yourself before you call the PR ready: `forge.py view` shows
`behind_by`, and a value above 0 means behind (null is unknown, so check
again). Do not rely on `merge_state` for this: without branch protection, or
with GitLab's merge-commit method, it stays CLEAN when the PR is behind.
If an overlapping PR makes this one obsolete, stop monitoring, report it to the
user, and ask before closing the PR unless closure was explicitly authorized.

If nothing has changed, stay quiet rather than posting filler comments. Stop
when `pr-wait` exits 0, or with another watcher when the merge gate passes on
the latest head. Merge only when the user explicitly requested it, and never
when `python3 <skill-dir>/../_lib/config.py get merge` prints `"never"`.
Otherwise report that the PR is ready. On GitLab, never turn on "merge when
pipeline succeeds" or auto-merge unless you may merge. Before you call the PR
ready, check that `forge.py view` shows `partial` false; if it is true, threads
were not read, so wait for the rate-limit reset and view again. Right before a
merge, run `git fetch` and check the PR again. Never merge when `merge_state`
is BEHIND or DIRTY, or when base commits that landed after the last green run
touch this PR's files (`forge.py compare <pr>`, or the event from `pr-wait`).
Rebase, push, and wait for green again. `behind_by` above 0 only says the base
moved. Without branch protection, or with GitLab's merge-commit method,
`merge_state` can stay CLEAN while the branch is behind, so check `compare`
before merging.
