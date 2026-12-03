"""Render one neutral description of a change request, poll by poll, as the output
of gh (GitHub) or glab (GitLab), so one scenario drives pr-wait on both forges.

A world is a dict: repo, required (GitHub only), pr_files, compare, and `polls`.
Each poll is what the forge reports at that poll: state, head, base, base_oid,
author, viewer, merge_state, checks, comments, reviews (on GitLab only the APPROVED ones show) and threads.
After the last poll, the last one repeats. A poll with `error` makes the first
read of that poll fail with that message.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "_lib" / "tests"))

from fakes import Cli, reply  # noqa: E402

Json = dict[str, Any]

HOST = {"github": "github.com", "gitlab": "gitlab.example.com"}
DEFAULT_POLL = {
    "state": "open", "head": "a1b2c3d4e5f60718293a4b5c6d7e8f9001122334",
    "base": "main", "base_oid": "00000000aaaaaaaabbbbbbbbccccccccdddddddd",
    "author": "alice", "viewer": "octo-dev", "merge_state": "CLEAN",
    "checks": [], "comments": [], "reviews": [], "threads": [],
}
GITLAB_STATUS = {
    "pass": "success", "fail": "failed", "cancel": "canceled", "pending": "running", "skipping": "skipped",
}
GITLAB_MERGE = {
    "CLEAN": "mergeable", "BEHIND": "need_rebase", "DIRTY": "conflict", "BLOCKED": "not_approved",
    "UNKNOWN": "checking", "DRAFT": "draft_status",
}


class World:
    def __init__(self, data: Json, forge: str) -> None:
        self.data, self.forge = data, forge
        self.host = HOST[forge]
        self.slug = data.get("repo", "acme/widgets")
        self.polls = [{**DEFAULT_POLL, **p} for p in data["polls"]]
        self.index = -1
        self.started = False  # GitLab: the first read of the MR is the existence check

    @property
    def poll(self) -> Json:
        return self.polls[min(max(self.index, 0), len(self.polls) - 1)]

    def advance(self) -> Json:
        self.index += 1
        return self.poll

    def url(self, number: int, anchor: str = "") -> str:
        if self.forge == "github":
            return f"https://github.com/{self.slug}/pull/{number}{anchor}"
        return f"https://{self.host}/{self.slug}/-/merge_requests/{number}{anchor}"


def get_url(argv: list[str]) -> bool:
    """`git -C PATH remote get-url --push NAME`"""
    return argv[:1] == ["git"] and "get-url" in argv


def make_cli(data: Json, forge: str) -> tuple[Cli, World]:
    world = World(data, forge)
    cli = Cli()
    cli.on(("git",), lambda argv, _i: reply(code=1))
    (github if forge == "github" else gitlab)(cli, world)
    return cli, world


# --- GitHub -----------------------------------------------------------------


def node(world: World, kind: str, item: Json) -> Json:
    return {
        "id": f"{kind}_kwDOAbCdEf8{item['id']:08d}", "url": world.url(7, f"#{kind.lower()}-{item['id']}"),
        "body": item.get("body", ""), "createdAt": f"2026-01-10T09:{item['id'] % 60:02d}:00Z",
        "author": {"login": item["author"], "__typename": "Bot" if item.get("bot") else "User"},
    }


def github_graphql(world: World, _argv: list[str], _input: str | None) -> Any:
    poll = world.advance()
    if poll.get("error"):
        return reply(stderr=poll["error"], code=1)
    reviews = []
    for r in poll["reviews"]:
        review = node(world, "PRR", r)
        review.update(state=r["state"], commit={"oid": r.get("commit", poll["head"])})
        reviews.append(review)
    threads = [
        {
            "id": f"PRRT_kwDOAbCdEf8{t['comments'][0]['id']:08d}", "isResolved": t.get("resolved", False),
            "path": t["path"], "line": t.get("line"),
            "comments": {"nodes": [node(world, "PRRC", c) for c in t["comments"]]},
        }
        for t in poll["threads"]
    ]
    pr = {
        "url": world.url(7), "title": "Add widget cache", "state": poll["state"].upper(),
        "headRefOid": poll["head"], "baseRefName": poll["base"], "mergeStateStatus": poll["merge_state"],
        "author": {"login": poll["author"]}, "baseRef": {"target": {"oid": poll["base_oid"]}},
        "comments": {"nodes": [node(world, "IC", c) for c in poll["comments"]]},
        "reviews": {"nodes": reviews}, "reviewThreads": {"nodes": threads},
    }
    data = {"viewer": {"login": poll["viewer"]}, "repository": {"pullRequest": pr}}
    return reply(json.dumps({"data": data}))


def github_checks(world: World, _argv: list[str], _input: str | None) -> Any:
    checks = world.poll["checks"]
    if world.poll.get("checks_error"):
        return reply(stderr=world.poll["checks_error"], code=1)
    if not checks:
        return reply(stderr="no checks reported on the 'widget-cache' branch", code=1)
    rows = [{"name": c["name"], "bucket": c["bucket"], "link": c.get("link", ""), "description": c.get("description", "")} for c in checks]
    code = 1 if any(c["bucket"] in ("fail", "cancel") for c in checks) else 8 if any(c["bucket"] == "pending" for c in checks) else 0
    return reply(json.dumps(rows), code=code)


def github_api(world: World, argv: list[str], _input: str | None) -> Any:
    """gh api for REST paths. The old pr-wait passes --jq, which is emulated here."""
    path = argv[2]
    jq = argv[argv.index("--jq") + 1] if "--jq" in argv else None
    required = world.data.get("required", [])
    if "/rules/branches/" in path:
        rules = [{"type": "required_status_checks", "ruleset_id": 1, "parameters": {"required_status_checks": [{"context": c} for c in required]}}] if required else []
        return reply("\n".join(required) + ("\n" if required else "")) if jq else reply(json.dumps(rules))
    if "/protection/required_status_checks" in path:
        return reply(stderr="gh: Not Found (HTTP 404)", code=1)
    if "/compare/" in path:
        if path.endswith("..." + world.poll["head"]):  # how far the head is behind the base
            behind = world.data.get("compare", {}).get("behind_by", 0)
            return reply(f"{behind}\n") if jq else reply(json.dumps({"behind_by": behind, "files": []}))
        files = world.data.get("compare", {}).get("files", [])
        return reply("".join(f"{f}\n" for f in files)) if jq else reply(json.dumps({"behind_by": 0, "files": [{"filename": f} for f in files]}))
    return reply(stderr=f"gh: Not Found (HTTP 404) {path}", code=1)


def github(cli: Cli, world: World) -> None:
    missing = world.data.get("missing")
    cli.on(("gh", "pr", "view"), lambda *_: reply(stderr=missing, code=1) if missing else reply('{"number": 7}'))
    cli.on(("gh", "repo", "view"), reply(json.dumps({"nameWithOwner": world.slug, "url": f"https://github.com/{world.slug}"})))
    cli.on(("gh", "api", "graphql"), lambda a, i: github_graphql(world, a, i))
    cli.on(("gh", "pr", "checks"), lambda a, i: github_checks(world, a, i))
    cli.on(("gh", "pr", "diff"), lambda *_: reply("".join(f"{f}\n" for f in world.data.get("pr_files", []))))
    cli.on(("gh", "api"), lambda a, i: github_api(world, a, i))
    # Without --repo, pr-wait looks at the push remote for the forge and asks `gh repo view` for the repo.
    cli.handlers.insert(0, (get_url, reply(f"https://github.com/{world.slug}.git\n")))


# --- GitLab -----------------------------------------------------------------


def note(world: World, item: Json, **extra: Any) -> Json:
    return {
        "id": item["id"], "body": item.get("body", ""), "system": False, "resolvable": False,
        "author": {"id": 100 + len(item["author"]), "username": item["author"], "bot": bool(item.get("bot"))},
        "created_at": f"2026-01-10T09:{item['id'] % 60:02d}:00.000Z", **extra,
    }


def gitlab_mr(world: World, poll: Json) -> Json:
    state = {"open": "opened", "merged": "merged", "closed": "closed"}[poll["state"]]
    return {
        "iid": 7, "title": "Add widget cache", "state": state, "sha": poll["head"], "target_branch": poll["base"],
        "source_branch": "widget-cache", "author": {"username": poll["author"]}, "web_url": world.url(7),
        "detailed_merge_status": GITLAB_MERGE[poll["merge_state"]], "has_conflicts": poll["merge_state"] == "DIRTY",
    }


def gitlab_discussions(world: World, poll: Json) -> list[Json]:
    out: list[Json] = [{"id": "f" * 40, "individual_note": True, "notes": [{**note(world, {"id": 1, "author": "alice"}), "system": True, "body": "added 1 commit"}]}]
    for c in poll["comments"]:
        out.append({"id": f"{c['id']:040x}", "individual_note": True, "notes": [note(world, c)]})
    for t in poll["threads"]:
        resolved = t.get("resolved", False)
        position = {"new_path": t["path"], "old_path": t["path"], "new_line": t.get("line")}
        notes = [note(world, c, resolvable=True, resolved=resolved, position=position) for c in t["comments"]]
        out.append({"id": f"{t['comments'][0]['id']:040x}", "individual_note": False, "notes": notes})
    return out


def gitlab_jobs(poll: Json) -> list[Json]:
    return [
        {"id": 7000 + i, "name": c["name"], "stage": "test", "status": GITLAB_STATUS[c["bucket"]], "allow_failure": False, "web_url": c.get("link", "")}
        for i, c in enumerate(poll["checks"])
    ]


def gitlab_api(world: World, argv: list[str], _input: str | None) -> Any:
    path = argv[2]
    project = f"projects/{quote(world.slug, safe='')}"
    rest = path[len(project):] if path.startswith(project) else None
    if path == "user":
        return reply(json.dumps({"username": world.poll["viewer"]}))
    if rest is None:
        return reply(stderr=f"glab: 404 Not Found (HTTP 404) {path}", code=1)
    if rest == "/merge_requests/7":
        if not world.started:
            world.started = True  # the existence check does not advance the poll
            if world.data.get("missing"):
                return reply(stderr=world.data["missing"], code=1)
            return reply(json.dumps(gitlab_mr(world, world.poll)))
        poll = world.advance()
        if poll.get("error"):
            return reply(stderr=poll["error"], code=1)
        return reply(json.dumps(gitlab_mr(world, poll)))
    poll = world.poll
    if rest.startswith("/merge_requests/7/discussions"):
        return reply(json.dumps(gitlab_discussions(world, poll)))
    if rest.startswith("/repository/branches/"):
        return reply(json.dumps({"name": poll["base"], "commit": {"id": poll["base_oid"]}}))
    if rest == "/merge_requests/7/pipelines":
        if poll.get("checks_error"):
            return reply(stderr=poll["checks_error"], code=1)
        if not poll["checks"]:
            return reply("[]")
        buckets = {c["bucket"] for c in poll["checks"]}
        status = "failed" if buckets & {"fail", "cancel"} else "running" if "pending" in buckets else "success"
        return reply(json.dumps([{"id": 3000, "sha": poll["head"], "status": status, "web_url": world.url(7, "#pipeline")}]))
    if rest.startswith("/pipelines/3000/jobs"):
        return reply(json.dumps(gitlab_jobs(poll)))
    if rest == "/merge_requests/7/approvals":
        approved = [{"user": {"id": 500 + r["id"], "username": r["author"]}} for r in poll["reviews"] if r["state"] == "APPROVED"]
        return reply(json.dumps({"approved": bool(approved), "approved_by": approved}))
    if rest.startswith("/pipelines/3000/bridges"):
        return reply("[]")
    if rest.startswith("/repository/commits/") and "/statuses" in rest:
        return reply("[]")
    if rest.startswith("/merge_requests/7/diffs"):
        return reply(json.dumps([{"old_path": f, "new_path": f} for f in world.data.get("pr_files", [])]))
    if rest.startswith("/repository/compare?"):
        old = rest.split("from=")[1].split("&")[0]
        if old == poll["head"]:
            return reply(json.dumps({"commits": [{"id": f"{i:040x}"} for i in range(world.data.get("compare", {}).get("behind_by", 0))], "diffs": []}))
        files = world.data.get("compare", {}).get("files", [])
        return reply(json.dumps({"commits": [], "diffs": [{"old_path": f, "new_path": f} for f in files]}))
    return reply(stderr=f"glab: 404 Not Found (HTTP 404) {path}", code=1)


def gitlab(cli: Cli, world: World) -> None:
    cli.on(("glab", "api"), lambda a, i: gitlab_api(world, a, i))
    cli.handlers.insert(0, (get_url, reply(f"git@{world.host}:{world.slug}.git\n")))
