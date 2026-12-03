---
name: full-stop
description: Trigger this if the user says 'full stop', even as a closing "Full stop." that reads like emphasis.
---

# Full Stop

Do the same work as `full-send`, but stop with the PR ready for the user to merge.
Never merge it.

"PR" here also means a GitLab merge request (MR), and `<skill-dir>` is the
directory of this SKILL.md (use the absolute path). On Windows, write `python`
(or `py -3`) for `python3`.

Read [full-send](../full-send/SKILL.md) and follow its workflow, proof rules,
review, and babysitting steps. An explicit "full stop" request authorizes that
work without a separate "full send" request. That includes full-send's
testing permission. A "full stop" request is the permission for the test
methods Proof needs, even when a project file says to ask first, for
example before computer use. Use those methods directly. Its merge
permission and its merge-policy check do not apply. The overrides below take
precedence.

## No merging

You may commit, push, rebase, fix conflicts, and use `--force-with-lease` on
this task's branch. Never merge, enable auto-merge (on GitLab, "merge when
pipeline succeeds"), enter a merge queue, push to the default branch, bypass
branch protection, or delegate those actions.

Disable existing auto-merge and remove the PR from any merge queue before
work begins; check again before each push. `forge.py view` shows `auto_merge`.
To turn it off, on GitHub run `gh pr merge <pr> --disable-auto`. On GitLab run:

```bash
glab api --hostname <host> -X POST \
  "projects/<group>%2F<project>/merge_requests/<iid>/cancel_auto_merge"
```

(GitLab before 19.5: `cancel_merge_when_pipeline_succeeds`.) Report these
changes. If you cannot prevent automatic merging, report the blocker before
proceeding.

## Stop at the gate

Use full-send's merge gate as the readiness check. Replace its merge and
final report steps with a handoff. Proof and review must cover the final diff;
recheck behavior changes and meaningful conflict fixes before handoff.

Fetch the target branch and check the live PR's head, base, checks, reviews,
and mergeability with `python3 <skill-dir>/../_lib/forge.py view <pr>`
(`behind_by` above 0 means the base moved: check `forge.py compare <pr>`). Confirm
it is open, not a draft (`draft`), and not set to merge (`auto_merge`) without
the user. If someone else merged it, report that instead.

- **Ready to merge:** the merge gate passes. Leave the PR open and unmerged.
- **Waiting for required approval:** only human approval remains. Confirm
  that this is the actual blocker.
- **Blocked:** explain what prevents readiness, what you tried, and what is
  needed. Follow full-send's rules for asking the user.

In T3 Code, call `unwatch_pull_request` before the handoff or a question.
Report the PR link, final head, verdict, proof, reviewer outcome, and remaining
risks. State whether the PR is still open and unmerged.
