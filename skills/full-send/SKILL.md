---
name: full-send
description: Trigger this if the user says 'full send'.
---

# Full Send

If the user triggered this, it's because they are not watching this thread, and
they want you to complete the work end-to-end autonomously. Your updates and
your final message go unread until long after you stop. You own the work from
its current state to a merged PR.

"PR" here also means a GitLab merge request (MR). Forge commands run as
`python3 <skill-dir>/../_lib/forge.py ...`, where `<skill-dir>` is the directory
of this SKILL.md (use the absolute path). On Windows, write `python` (or
`py -3`) for `python3`.

If the user did not explicitly request "full send" in some clear way, do not
assume full autonomy. If they did, everything below applies.

The user grants you permission to:

- Merge the PR once the merge gate passes.
- Force-push the PR's own branch with `--force-with-lease` after a rebase.
- Use the test methods that Proof needs, without asking first.

Read the merge policy first: `python3 <skill-dir>/../_lib/config.py get merge`
(a repo's `.tstack.toml` can only make it stricter). If it prints `"never"`,
the user does not let agents merge, so act as `full-stop`: read
[full-stop](../full-stop/SKILL.md) and follow it. If it prints `"ask"` (the
default), the grant above stands.

## Testing permission

A "full send" request is the permission. If a project file or other
instruction says to ask before a test method, or to leave testing to the
user, this request replaces that rule for this task.

That includes ask-first rules for computer use, browser automation,
simulators and devices, running the app or a dev server, screenshots, and
visual checks. Use the method that gives direct proof. List it in the
report.

Rules about how to test still apply. Follow rules that name the correct
command, fixture, or check. This permission only removes the ask-first or
leave-it-to-the-user step. If a preferred method cannot prove the change,
use a gated method under this permission.

It covers only the tests needed for this task. It does not add permission
for the steps under "Asking the user", such as production changes or data
deletion. It also does not bypass a harness or system approval prompt if
one appears.

## Steps

1. **Finish the change.** Complete the goal from the user's request with the
   smallest change that works. Fix the case that happened, not every case
   that could. If you are on the default branch, create a branch first.
2. **Prove it.** Get proof for every change you made. See "Proof".
3. **Get feedback.** Use the `sol-loop` skill to verify changes.
4. **File the PR** with the `file-pr` skill. Rebase onto the latest default
   branch first. Add one short line to the description that says how you proved
   the change.
5. **Babysit the PR** with the `babysit-pr` skill. Fix real findings and CI
   failures. Get proof for each fix before you push it.
6. **Merge** when the merge gate passes.
7. **Report** in your final message: the PR link, the merge commit, your proof,
   and each decision you made for the user.

Stay active from step 1 to step 7. If you end your turn while checks or bots are
pending, the work stops, because nobody will prompt you again. Wait with the
watcher from `babysit-pr`, so something wakes you when the PR changes.
`babysit-pr` names it for each harness; in T3 Code it is
`watch_pull_request`. If you stop before the merge, call
`unwatch_pull_request` first.

## Proof

Proof is evidence you observed yourself in this session: command output, a
reproduction, a screenshot. Use the most direct proof the change allows:

- Reproduce the original failure, apply the fix, then watch the same
  reproduction pass.
- Run the checks that the repo's CI runs (typecheck, lint, tests).
- Add one focused test that fails without the fix, when the behavior has none
  and the repo has a test setup.
- For UI and runtime behavior, run the app and look at the change. Green mocked
  tests do not prove that the user experience works. Attach screenshots to the
  PR when they help and you have a way to upload them.

When you cannot find a way to prove a change, you do not have full confidence.
Ask the user.

## Merge gate

Full confidence means all of these are true on the latest commit:

- Your proof covers every change in the diff.
- Required checks are green (on GitLab, every pipeline job).
- Review bots have finished, and each finding is fixed or dismissed with a
  written reason.
- No human review still requests changes.
- The branch is up to date with the default branch, and the forge reports it as
  mergeable.

Read the gate from `python3 <skill-dir>/../_lib/forge.py view <pr>`:
`mergeability` is `clean` (not `behind` or `conflict`), the checks pass, and no
thread is unresolved. Also require `partial` to be false. When it is true, the
GitHub GraphQL limit is used up and threads were not read, so wait for the reset
(`python3 <skill-dir>/../_lib/forge.py rate`) and view again before merging.
`behind_by` above 0 only says the base moved, and `mergeability` can stay
`clean` while behind (no branch protection, or GitLab's merge-commit method), so
also run `forge.py compare <pr>`: never merge when base commits that landed
after the last green run touch this PR's files.

Merge with the method the repo uses. Check the allowed methods and recent merged
PRs, then run `gh pr merge` or `glab mr merge` with that method. If the repo
uses a merge queue or auto-merge, stay until the forge reports the PR as merged.
Use GitLab's "merge when pipeline succeeds" or auto-merge only under the merge
permission above: `gh pr merge --auto` (and GitLab auto-merge) merges at once
when the PR has no required checks, so never use it as a way to wait. Merge
through branch protection as configured. Never use
`--admin` or other bypasses. You can ignore automated reviews that request
"needs human review" if you have high confidence in your changes.

## Asking the user

A question in a normal message goes unseen, and the thread looks done. To ask
the user something, use the harness's question tool so the thread shows that
it is waiting: `AskUserQuestion` in Claude Code, `request_user_input` in Codex,
or the question tool your harness has. Put all the context in the question:
the PR link, what blocks you, and the options with your recommendation first.

Ask only when you cannot continue alone:

- You cannot prove the change.
- The merge gate cannot pass, and you cannot fix that yourself.
- The next step is outside the grant above: deleting data, touching production,
  changing things outside the repo, closing a PR, or force-pushing any other
  branch.
- The goal is ambiguous in a way that changes the result.
- Another PR makes this one obsolete.

Decide everything else yourself with sensible defaults, and list those decisions
in the report.

If no question tool is available, or the tool returns no answer, take the safe
path: leave the PR open and unmerged, and start your final message with the
question.
