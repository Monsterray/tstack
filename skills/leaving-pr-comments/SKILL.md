---
name: leaving-pr-comments
description: Use whenever leaving comments on GitHub or GitLab.
---

# Leaving PR Comments

"PR" here also means a GitLab merge request (MR). Post and resolve with
`python3 <skill-dir>/../_lib/forge.py`, where `<skill-dir>` is the directory of
this SKILL.md (use the absolute path). On Windows, write `python` (or
`py -3`) for `python3`.

Prefix every agent-authored comment left on the user's behalf with this note
callout:

```md
> [!NOTE]
> 🤖 **<model> responding on behalf of <user>**

Actual comment starts here.
```

GitHub renders the callout. GitLab renders it from 17.10 (gitlab.com always
does; for a self-hosted GitLab, check with `glab api version --hostname
gitlab.example.com`). On an older GitLab it would show as plain text, so use a
blockquote with a bold first line instead:

```md
> 🤖 **<model> responding on behalf of <user>**

Actual comment starts here.
```

Use the verified public name of the model that wrote the comment, and the
user's name or forge login.

If the harness does not expose a model name, use the harness name. Do not guess.

Before posting, check the entire comment, including quoted text and
attachments, for secrets and private details.

Keep the attribution inside the note (or blockquote) and the actual reply
outside it. The context line must start with the robot emoji. Do not add a
horizontal rule, Setext underline, heading, signature footer, or a second
attribution.

Apply this format to top-level PR comments, inline review comments, replies to
bots or reviewers, and written explanations used before resolving or
dismissing feedback. Do not add it to PR descriptions, commit messages, or text
the user explicitly asked to post verbatim without attribution.

Write the comment itself in a direct style:

- Lead with the conclusion.
- Cite the relevant code, behavior, check, or reproduction.
- Keep it concise and avoid filler, canned thanks, or status narration.
- Distinguish verified facts from judgment.

Preview the final Markdown before posting so quoting and blank lines render as
shown. Write the comment to a file and post it:

```bash
python3 <skill-dir>/../_lib/forge.py comment <pr> --body-file <file> [--thread <id>]
```

On Windows, always pass a file: Windows PowerShell 5.1 turns non-ASCII into `?`
when piping to `--body-file -`. `--thread` replies inside a review thread.
`forge.py view <pr>` lists the thread ids. After posting, verify that the forge
returned the comment URL. Resolve a review thread, with
`forge.py resolve <pr> <thread>`, only after its response was posted
successfully.
