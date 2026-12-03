---
name: council
description: Trigger this if the user says 'council'.
---

# Council

"PR" here also means a GitLab merge request (MR).

Before an audit, address outstanding PR comments, fix known issues, and run
relevant checks. Give council the updated implementation; do not defer known
fixes until reviews return. If the user wants to discard the implementation
and explore new ideas, skip fixes to code being replaced.

Bring in three delegates to help with the user's request, usually for review
or feedback. Use one strong model from each of three different providers, at
high reasoning effort. If the user's instructions name council members, use
those. Otherwise use the members from
`python3 <skill-dir>/../_lib/config.py get council.members`, where `<skill-dir>`
is the directory of this SKILL.md (use the absolute path). On Windows, write
`python` (or `py -3`) for `python3`. The defaults are the latest flagship model
from each provider, for example Claude Opus, GPT Sol, and Gemini Pro.

Reach each member by the route that `config.py get routes` names for its model
(`t3`, `codex`, `claude-subagent`, or `gemini`). Without one, take the first
that applies:

1. In T3 Code, use `orchestrator_capabilities` to resolve the models, then
   `delegate_task` to start one delegate per model in parallel.
2. For OpenAI models, run the Codex CLI with the member's model and effort:
   `codex exec -m <model> -c model_reasoning_effort="high" -s read-only
   "<request and context>"`. If `codex` is not on PATH, the Codex desktop app
   ships one (on Windows, `%LOCALAPPDATA%\OpenAI\Codex\bin\<build>\codex.exe`).
3. For Google models, run the Gemini CLI: `gemini -m <model>
   --approval-mode plan -p "<request and context>"`. Plan mode keeps it
   read-only.
4. For Claude models, use a native Claude subagent in your harness.

Start the delegates in parallel. If you cannot reach three providers, or a named
member is unavailable, report it instead of substituting.

Give each delegate the request and relevant context. For review or feedback,
keep their work read-only. Collect their responses and summarize the useful
findings, disagreements, and recommended next steps.

Do not wait idle. When a result arrives, check its findings against the code
at once and decide what to fix while the other delegates run. Do not edit
files while a delegate still reviews the same checkout. If the user's
instructions mark a delegate as non-blocking, do not wait for it; treat a
late result as feedback and do not record its score.

For a code review, ask each delegate for a score out of 10.
Count each full review pass as one round.
A fresh review after fixes starts a new round.

If the work ends in a pull request, put the results in the PR description.
Put this section before the model and harness line at the end:

```markdown
## Council review

Rounds: 2

| Delegate | Round 1 | Round 2 |
| --- | --- | --- |
| Claude Opus | 7/10 | 9/10 |
| GPT Sol | 8/10 | 10/10 |
| Gemini Pro | 7/10 | 9/10 |
```

If a delegate gives no score, write `no score`. Do not invent one.
If the PR is open, edit the description. Do not post a comment for this.
If there is no PR, put the same results in the final reply only.

If you agree with their recommendations, make the changes and request a fresh
review after. Continue this process until all delegates are satisfied with the
outcome.

Do not let repeated reviews result in scope creep. It is your job to fight to
keep scope limited.
