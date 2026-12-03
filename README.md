# tstack

The agent skills I use every day, cleaned up so anyone can use them. They work
in Claude Code and Codex. Some use [T3 Code](https://github.com/pingdotgg/t3code)
features when they are available and fall back to native tools when they are
not.

## Skills

| Skill | Say | What it does |
|---|---|---|
| `full-send` | "full send" | Takes a change to a merged PR with nobody watching: proves it, reviews it, files it, babysits it, merges it. |
| `full-stop` | "full stop" | Same as `full-send`, but stops when the PR is ready for you to merge. |
| `council` | "council" | Gets review from three models from different providers, and loops until they agree. |
| `sol-loop` | "sol loop" | Reviews a change with GPT Sol in a loop until both agents agree. |
| `file-pr` | "file a PR" | Files a short PR that leads with the problem, not an inventory of changes. |
| `takeover` | "take over" | Finishes someone else's PR, branch, or agent thread, and keeps their credit. |
| `babysit-pr` | "babysit" | Watches a PR through CI and review bots, and fixes the real findings. |
| `modernize` | "modernize" | Rebases an old PR and decides if it should still exist. |
| `leaving-pr-comments` | (automatic) | Formats comments that an agent posts on your behalf. |

Some skills call others. Install the ones they need too:

- `full-send` uses `sol-loop`, `file-pr`, and `babysit-pr`.
- `full-stop` uses `full-send`.
- `takeover` uses `modernize`, `file-pr`, `babysit-pr`, and `leaving-pr-comments`.
- `file-pr`, `babysit-pr`, and `modernize` use `leaving-pr-comments`.

## Install

```bash
git clone https://github.com/t3dotgg/tstack
cp -R tstack/skills/* ~/.claude/skills/   # Claude Code
cp -R tstack/skills/* ~/.codex/skills/    # Codex
```

Copy `skills/_lib` too, as a sibling of the skill folders, like the commands
above do. `babysit-pr` imports its GitHub and GitLab code from `_lib/forge.py`
and stops with an error if it can't find it. The other skills run `forge.py` and
`_lib/config.py` by path. If you copy skills one at a time, copy `_lib` along
with them.

## Requirements

- An authenticated [GitHub CLI](https://cli.github.com) (`gh`), or
  [GitLab CLI](https://gitlab.com/gitlab-org/cli) (`glab`) for GitLab.
- `python3` for `babysit-pr`'s `pr-wait` script and the `_lib` scripts (on
  Windows, `python` or `py -3`).
- `skills/_lib` installed next to the skill folders (`forge.py` and `config.py`;
  reading the config file needs Python 3.11+).
- `council` and `sol-loop` need subagents on other providers' models. T3 Code
  does this with `delegate_task`. Otherwise they run the `codex` or `gemini`
  CLI, or a native Claude subagent.

## Make them yours

These are starting points. Edit them. Put personal settings, like which models
sit on your council, in `~/.config/tstack/config.toml` (Windows:
`%APPDATA%\tstack\config.toml`), so you can update the skills without losing
them. A `.tstack.toml` at a repo's root overrides it for that repo, but it can
only make `merge` stricter. Missing keys mean the skills' defaults.

```toml
merge = "ask"            # never | ask
[council]
members = ["claude-opus", "gpt-sol", "gemini-pro"]
[reviewer]
model = "gpt-sol"        # used by sol-loop
[routes]                 # how to reach a model: t3 | codex | claude-subagent | gemini
gpt-sol = "codex"
[gitlab]                 # only for GitLab served under a path (or put it in $GITLAB_HOST)
roots = ["example.com/gitlab"]
```

For such a GitLab, tstack splits remote and MR URLs below the root; also run
`glab config set subfolder gitlab --host example.com` so glab's own calls reach
it. ssh remotes carry no root, so they need no entry, but an MR URL (https) still
needs it. Only your user config and `$GITLAB_HOST` count: `[gitlab]` in a repo's
`.tstack.toml` is ignored with a warning.

`python3 skills/_lib/config.py show` prints what the skills will read. Anything
else, such as notes for your agent, still goes in your `CLAUDE.md` or
`AGENTS.md`.

## License

[MIT](LICENSE)
