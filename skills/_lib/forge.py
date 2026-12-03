#!/usr/bin/env python3
"""forge: one interface to GitHub pull requests and GitLab merge requests.

  forge.py view <cr> [--since TIMESTAMP]
  forge.py checks <cr>
  forge.py create --title TEXT --body-file FILE|- [--base BRANCH] [--head BRANCH] [--draft]
  forge.py comment <cr> --body-file FILE|- [--thread ID]
  forge.py resolve <cr> <thread>
  forge.py compare <cr> [--old SHA --new SHA]
  forge.py rate

Every command takes [--repo [HOST/]SLUG] [--forge github|gitlab] [--path DIR].
<cr> is a change request number or URL. Output is JSON on stdout (UTF-8). Errors
go to stderr and exit 1; bad arguments exit 2.

Which repo a command acts on:
  --repo HOST/SLUG   exactly that, when HOST is github.com, gitlab.com, a name with a
                     github or gitlab label (gitlab.example.com), $GH_HOST, $GITLAB_HOST,
                     a `[gitlab] roots` host, the checkout's push remote host, or a host
                     gh or glab is logged in to (asked once). Any other first part is part
                     of a GitLab SLUG (group.x/sub/proj), unless --forge github.
  --repo SLUG        on GitHub, $GH_HOST or github.com, whatever the checkout
                     is. With --forge gitlab, the host of the checkout.
  no --repo          GitHub: what `gh repo view` resolves in --path. That is
                     $GH_REPO, else the remote that `gh repo set-default` chose,
                     else the only GitHub remote. In a fork checkout it is the
                     parent repo when gh resolved it so. GitLab: the push remote
                     of the checkout (glab has no resolved default to ask).

GitLab served under a path (https://example.com/gitlab/group/proj): name the root
in `[gitlab] roots = ["example.com/gitlab"]` of the tstack config, or in the path
of $GITLAB_HOST. Remote and MR URLs are then split below the root, and the host
stays example.com. Also set glab's own `subfolder` for that host
(`glab config set subfolder gitlab --host example.com`) so its calls reach it.

This module is the only place in tstack that runs `gh` or `glab`. Scripts import
it; skills run it. `glab` defaults to gitlab.com, so every glab call passes the
detected host, which makes self-hosted GitLab work.

A change request is a dict with these keys:
  number, url, title, author, viewer (the logged-in user)
  state          open | merged | closed
  head, base     head commit SHA, base branch name
  base_sha       tip of the base branch now
  head_ref       source branch name
  head_repo      HOST/OWNER/NAME of the source repo (GitLab: HOST/source project
                 path); null if unknown, for example a deleted fork
  is_cross_repo  true when the source branch lives in another repo (a fork)
  auto_merge     true when auto-merge (GitHub) or merge-when-pipeline-succeeds
                 (GitLab) is set
  draft          true for a draft PR or MR
  merge_state    GitHub's mergeStateStatus vocabulary (CLEAN, BEHIND, DIRTY,
                 BLOCKED, UNSTABLE, HAS_HOOKS, DRAFT, UNKNOWN). GitLab's
                 detailed_merge_status is mapped into it.
  mergeability   clean | behind | conflict | blocked | unknown
  comments       top-level comments: id, url, body, author, bot, created
  reviews        reviews, the same keys plus state and commit; on GitLab only
                 the approvals (state approved, empty body, no created time)
  threads        id, path, line, resolved, comments
  unresolved     the URL of the first comment of each unresolved thread
  cursor         the newest created time seen, for `view --since`
  partial        false; true when GitHub's GraphQL limit was used up and the
                 REST fallback read the PR without comments or threads

Checks are dicts of name, bucket (pass, fail, cancel, pending, skipping), link
and description. On GitHub they are the check runs and statuses of the head. On
GitLab they are the jobs of the head pipeline (and of the pipelines its bridge jobs
trigger, named "bridge / job") and the external commit statuses of
the head.

The CLI `view` command adds `behind_by` (commits on the base branch that the
head lacks; null if unknown); Forge.view does not set it.
GitHub's merge_state is BEHIND only when the base requires up-to-date branches,
and GitLab's only with the fast-forward merge method, so read `behind_by`.
"""

from __future__ import annotations

import argparse
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence
from urllib.parse import quote, urlsplit

Json = dict[str, Any]

TRANSIENT = re.compile(
    r"HTTP (5\d\d|429)|rate limit|timed? ?out|connection (reset|refused)|EOF|"
    r"temporar|could not resolve host|TLS handshake|Something went wrong|"
    r"Bad Gateway|Service Unavailable|Gateway Time-?out|Too Many Requests",
    re.IGNORECASE,
)
RATE_LIMITED = re.compile(r"rate limit|RATE_LIMITED|Too Many Requests|HTTP 429", re.IGNORECASE)
# Review bots and similar accounts that GitLab does not flag as bots.
BOT_LOGIN = re.compile(r"(\[bot\]|[-_]bot$|_bot_|^project_\d+_bot)", re.IGNORECASE)
# gh pr checks buckets, worst first. Duplicate names collapse to the worst bucket.
RANK = {"fail": 4, "cancel": 3, "pending": 2, "pass": 1, "skipping": 0}

QUERY = """
query($owner: String!, $name: String!, $number: Int!) {
  viewer { login }
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      url title state headRefOid baseRefName mergeStateStatus
      isDraft headRefName isCrossRepository
      headRepository { nameWithOwner }
      autoMergeRequest { enabledAt }
      author { login }
      baseRef { target { oid } }
      comments(last: 100) { nodes { id url body createdAt author { login __typename } } }
      reviews(last: 100) {
        nodes { id url state body createdAt commit { oid } author { login __typename } }
      }
      reviewThreads(last: 100) {
        nodes {
          id isResolved path line
          comments(first: 100) { nodes { id url body createdAt author { login __typename } } }
        }
      }
    }
  }
}
"""

REPLY_MUTATION = """
mutation($thread: ID!, $body: String!) {
  addPullRequestReviewThreadReply(input: {pullRequestReviewThreadId: $thread, body: $body}) {
    comment { url }
  }
}
"""

RESOLVE_MUTATION = """
mutation($thread: ID!) {
  resolveReviewThread(input: {threadId: $thread}) { thread { isResolved } }
}
"""

MERGEABILITY = {
    "CLEAN": "clean", "HAS_HOOKS": "clean", "UNSTABLE": "clean",
    "BEHIND": "behind", "DIRTY": "conflict",
    "BLOCKED": "blocked", "DRAFT": "blocked",
}
GITLAB_MERGE_STATE = {
    "mergeable": "CLEAN", "need_rebase": "BEHIND", "conflict": "DIRTY",
    "checking": "UNKNOWN", "unchecked": "UNKNOWN", "preparing": "UNKNOWN",
    "approvals_syncing": "UNKNOWN", "not_open": "UNKNOWN",
    "draft_status": "DRAFT",
}
GITLAB_JOB_BUCKET = {
    "success": "pass", "failed": "fail", "canceled": "cancel", "canceling": "cancel",
    "skipped": "skipping", "manual": "skipping",
}
CHECK_RUN_BUCKET = {
    "success": "pass", "neutral": "pass", "skipped": "skipping", "cancelled": "cancel",
}


class ForgeError(Exception):
    def __init__(self, message: str, transient: bool = False) -> None:
        super().__init__(message)
        self.transient = transient


class UsageError(ForgeError):
    """The caller gave something that is not a change request or repo."""


class ToolMissing(ForgeError):
    """gh or glab is not installed."""


def log(message: str) -> None:
    print(f"forge: {message}", file=sys.stderr, flush=True)


def describe(args: list[str]) -> str:
    """The command and its first words, without `--hostname HOST`."""
    words = [a for i, a in enumerate(args) if a != "--hostname" and args[i - 1] != "--hostname"]
    return " ".join(words[:3])


def is_429(proc: subprocess.CompletedProcess[str]) -> bool:
    """True when the call got an HTTP 429: the status line of `--include` output
    (`HTTP/2.0 429 ...`) or glab's `(HTTP 429)` or bare `glab: HTTP 429` on stderr, not any "429" in a path."""
    lines = proc.stdout.lstrip().splitlines()
    return bool((lines and re.match(r"HTTP/\S+ 429\b", lines[0])) or re.search(r"\bHTTP 429\b", proc.stderr))


def text_of(data: bytes | str) -> str:
    """UTF-8 text with universal newlines, as `text=True` would give."""
    if isinstance(data, bytes):
        data = data.decode("utf-8", errors="replace")
    return data.replace("\r\n", "\n")


def run(
    args: list[str], allow: tuple[int, ...] = (0,), input_text: str | None = None, cwd: str | Path | None = None,
    retry: bool = True, final_429: bool = False,
) -> subprocess.CompletedProcess[str]:
    """Run gh or glab. Retries transient failures (HTTP 5xx or 429, network) with backoff
    unless retry is False. With final_429 a 429 is a final answer, not retried."""
    delay = 2
    for attempt in range(5):
        try:
            # Bytes in and out: text mode would turn \n in a body into \r\n on Windows.
            proc = subprocess.run(
                args, capture_output=True, input=input_text.encode("utf-8") if input_text is not None else None, cwd=cwd,
            )
            proc.stdout, proc.stderr = text_of(proc.stdout), text_of(proc.stderr)
        except FileNotFoundError:
            raise ToolMissing(f"{args[0]} is not installed or not on PATH")
        transient = proc.returncode != 0 and bool(TRANSIENT.search(proc.stderr))
        if final_429 and proc.returncode != 0 and is_429(proc):
            transient = False
        if proc.returncode in allow and (not transient or not retry):
            return proc
        lines = proc.stderr.strip().splitlines()
        message = lines[-1] if lines else f"{args[0]} exited {proc.returncode}"
        if not transient or not retry or attempt == 4:
            raise ForgeError(message, transient)
        log(f"{describe(args)}: {message}; retry in {delay}s")
        time.sleep(delay)
        delay *= 2
    raise AssertionError("unreachable")


def json_stream(text: str) -> list[Any]:
    """Every JSON value in text. `gh api --paginate` and `glab api --paginate`
    print one value per page, back to back."""
    decoder, index, values = json.JSONDecoder(), 0, []
    text = text.strip()
    while index < len(text):
        value, index = decoder.raw_decode(text, index)
        values.append(value)
        while index < len(text) and text[index].isspace():
            index += 1
    return values


def json_values(text: str) -> Any:
    """One JSON value, or the pages of a paginated list joined into one list."""
    values = json_stream(text)
    if values and all(isinstance(v, list) for v in values):
        return [item for v in values for item in v]
    return values[0] if values else None


def when(text: str | None) -> datetime:
    """Parse a GitHub or GitLab timestamp. Missing or bad values sort first."""
    try:
        return datetime.fromisoformat((text or "").replace("Z", "+00:00"))
    except ValueError:
        return datetime.min.replace(tzinfo=timezone.utc)


def bot_like(login: str) -> bool:
    return bool(BOT_LOGIN.search(login))


def rollup(checks: dict[str, Json], required: set[str] | frozenset[str] = frozenset()) -> str:
    """pass, fail, pending or none. Required checks decide when the base branch
    has any, and a required check that has not started counts as pending. With
    none required, every check counts."""
    gate = set(required) or set(checks)
    if not gate:
        return "none"
    buckets = [checks[name]["bucket"] if name in checks else "pending" for name in gate]
    if any(b in ("fail", "cancel") for b in buckets):
        return "fail"
    return "pending" if any(b == "pending" for b in buckets) else "pass"


def new_comments(cr: Json, since: str | None, skip: Sequence[str] = ()) -> list[Json]:
    """Comments, review bodies and thread comments created after `since`, oldest
    first. Authors in `skip` are left out (default: the author and the viewer)."""
    mine = set(skip) or {cr["author"], cr["viewer"]}
    items = list(cr["comments"]) + [r for r in cr["reviews"] if r["body"].strip()]
    items += [c for t in cr["threads"] for c in t["comments"]]
    cutoff = when(since)
    fresh = [c for c in items if c["author"] not in mine and (not since or when(c["created"]) > cutoff)]
    return sorted(fresh, key=lambda c: when(c["created"]))


def newest(cr: Json, since: str | None) -> str | None:
    stamps = [c["created"] for c in cr["comments"] + cr["reviews"] if c["created"]]
    stamps += [c["created"] for t in cr["threads"] for c in t["comments"] if c["created"]]
    return max(stamps, key=when, default=since)


# --- repo detection ---------------------------------------------------------


@dataclass(frozen=True)
class Repo:
    forge: str  # github | gitlab
    host: str
    slug: str


def git(path: str | Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(path), *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
    return proc.stdout.strip() if proc.returncode == 0 else ""


def push_url(path: str | Path) -> str:
    """The push URL of the remote that this checkout's branch pushes to."""
    branch = git(path, "symbolic-ref", "--short", "-q", "HEAD")
    candidates = [
        git(path, "config", f"branch.{branch}.pushRemote") if branch else "",
        git(path, "config", "remote.pushDefault"),
        git(path, "config", f"branch.{branch}.remote") if branch else "",
    ]
    name = next((c for c in candidates if c and c != "."), "origin")
    url = git(path, "remote", "get-url", "--push", name)
    if not url:
        raise UsageError(f"no push remote '{name}' in {path}")
    return url


def clean_root(value: str) -> str:
    """HOST[:PORT][/PATH] of a GitLab root, from a host or URL: no scheme, no slashes
    at the ends, host in lowercase."""
    value = re.sub(r"^[a-z][a-z0-9+.-]*://", "", value.strip(), flags=re.IGNORECASE)
    host, _, path = value.rsplit("@", 1)[-1].strip("/").partition("/")
    return f"{host.lower()}/{path.strip('/')}" if path.strip("/") else host.lower()


def gitlab_roots(path: str | Path = ".", env: Mapping[str, str] | None = None) -> list[str]:
    """The URL roots that GitLab is served under (`example.com/gitlab`), longest first:
    the path of $GITLAB_HOST, and `[gitlab] roots` in the tstack config. A root without
    a path only names a host. Nothing is probed over the network."""
    env = os.environ if env is None else env
    roots = [clean_root(env["GITLAB_HOST"])] if env.get("GITLAB_HOST", "").strip() else []
    spec = importlib.util.spec_from_file_location("tstack_config", Path(__file__).with_name("config.py"))
    config = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(config)  # type: ignore[union-attr]
    try:
        roots += [clean_root(r) for r in config.load(str(path))[0]["gitlab"]["roots"]]
    except config.ConfigError as error:
        raise UsageError(f"tstack config: {error}") from None
    return sorted(dict.fromkeys(roots), key=len, reverse=True)


def strip_root(host: str, path: str, roots: Sequence[str]) -> tuple[str, str]:
    """`path` below the GitLab root that `host` is served under: with the root
    example.com/gitlab, ("example.com", "gitlab/g/p") gives ("example.com", "g/p")."""
    path = path.strip("/")
    for root in roots:
        root_host, _, root_path = root.partition("/")
        if root_host == host and root_path and (path + "/").startswith(root_path + "/"):
            return host, path[len(root_path):].strip("/")
    return host, path


def split_remote(url: str, roots: Sequence[str] = ()) -> tuple[str, str]:
    """Host (with port for http and https) and slug from a git remote URL. The
    GitLab root of an http or https URL (see gitlab_roots) is not part of the slug;
    ssh URLs never have it."""
    url = url.strip()
    scp = re.fullmatch(r"(?:[^@/\s]+@)?([^:/\s]+):(?!//)(.+)", url)
    if scp and "://" not in url:
        host, path = scp.groups()
    else:
        parts = urlsplit(url)
        if not parts.hostname:
            raise UsageError(f"cannot read a host from remote '{url}'")
        host = parts.hostname
        if parts.scheme in ("http", "https") and parts.port:
            host = f"{host}:{parts.port}"
        path = parts.path
        if parts.scheme in ("http", "https"):
            host, path = strip_root(host.lower(), path, roots)
    slug = re.sub(r"(\.git)?/*$", "", path.strip("/"))
    if "/" not in slug:
        raise UsageError(f"cannot read owner/name from remote '{url}'")
    return host.lower(), slug


def named_forge(host: str) -> str | None:
    """github or gitlab when the host name says so, else None."""
    name = host.split(":")[0]
    labels = name.split(".")
    if "github" in labels or name.endswith(".ghe.com"):
        return "github"
    return "gitlab" if "gitlab" in labels else None


def probe_forge(host: str, only: str | None = None) -> str | None:
    """github or gitlab, whichever CLI (just `only` if given) is logged in at `host`, else None."""
    for tool, kind in (("gh", "github"), ("glab", "gitlab")):
        if only and kind != only:
            continue
        try:
            proc = subprocess.run([tool, "auth", "status", "--hostname", host], capture_output=True, text=True)
        except FileNotFoundError:
            continue
        if proc.returncode == 0:
            return kind
    return None


def forge_of(host: str, forced: str | None = None) -> str:
    """github or gitlab. Known names decide at once. For any other host, ask
    which CLI is logged in there."""
    if forced:
        return forced
    found = named_forge(host) or probe_forge(host)
    if found:
        return found
    raise UsageError(f"cannot tell whether {host} is GitHub or GitLab. Pass --forge github|gitlab.")


def root_hosts(roots: Sequence[str]) -> set[str]:
    return {r.partition("/")[0] for r in roots}


def detect(path: str | Path = ".", forced: str | None = None, roots: Sequence[str] | None = None) -> Repo:
    """The forge, host and slug of the push remote of the checkout in `path`."""
    roots = gitlab_roots(path) if roots is None else roots
    host, slug = split_remote(push_url(path), roots)
    return Repo(forge_of(host, forced or ("gitlab" if host in root_hosts(roots) else None)), host, slug)


def check_slug(repo: Repo) -> None:
    pattern = r"[\w.-]+/[\w.-]+" if repo.forge == "github" else r"[\w.-]+(?:/[\w.-]+)+"
    if not re.fullmatch(pattern, repo.slug):
        first = repo.slug.split("/")[0]
        hint = ""
        if repo.forge == "github" and "." in first and repo.slug.count("/") > 1:
            hint = (f". If {first} is a host, log gh or glab in to it, pass HOST/owner/name with "
                    "--forge github, or set GH_HOST or GITLAB_HOST")
        raise UsageError(f"'{repo.slug}' is not owner/name{hint}")


def parse_url(raw: str, roots: Sequence[str] = ()) -> tuple[Repo, int] | None:
    """Repo and number from a PR or MR URL, or None if raw is not one. The GitLab
    root (see gitlab_roots) is not part of the MR's slug."""
    raw = raw.strip()
    pull = re.fullmatch(r"https?://([^/\s]+)/([^/\s]+/[^/\s]+)/pull/(\d+)(?:[/?#]\S*)?", raw)
    if pull:
        return Repo("github", pull.group(1).lower(), pull.group(2)), int(pull.group(3))
    merge = re.fullmatch(r"https?://([^/\s]+)/([^\s?#]+?)/(?:-/)?merge_requests/(\d+)(?:[/?#]\S*)?", raw)
    if merge:
        host, slug = strip_root(merge.group(1).lower(), merge.group(2), roots)
        return Repo("gitlab", host, slug), int(merge.group(3))
    return None


def host_of_url(url: str) -> str:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    return f"{host}:{parts.port}" if parts.port else host


def gh_repo(path: str | Path, env: Mapping[str, str]) -> Repo:
    """The repo `gh` itself resolves for the checkout in `path`: $GH_REPO, else the
    remote that `gh repo set-default` chose (the parent repo in a fork), else the
    only GitHub remote. The old pr-wait asked `gh repo view` the same way."""
    named = env.get("GH_REPO", "").strip()
    if named:
        parts = named.split("/")
        if len(parts) > 2:
            return Repo("github", parts[0].lower(), "/".join(parts[1:]))
        return Repo("github", (env.get("GH_HOST") or "github.com").lower(), named)
    data = json.loads(run(["gh", "repo", "view", "--json", "nameWithOwner,url"], cwd=path).stdout)
    return Repo("github", host_of_url(data["url"]), data["nameWithOwner"])


def detected_forge_is(host: str, kind: str) -> bool:
    """Whether the checkout's own host is `kind` when nothing is forced. A host
    that cannot be told apart counts as a match, so a self-hosted GitLab stays."""
    try:
        return forge_of(host) == kind
    except ForgeError:
        return True


def bare_host(value: str) -> str:
    """HOST[:PORT], lowercase, from a host or URL such as https://Example.com:8443/x."""
    value = re.sub(r"^[a-z][a-z0-9+.-]*://", "", value.strip(), flags=re.IGNORECASE)
    return value.split("/")[0].rsplit("@", 1)[-1].lower()


def known_host(host: str, env: Mapping[str, str], here: Repo | None, roots: Sequence[str] = ()) -> bool:
    """Whether `host` is one we know without asking a server: github.com, gitlab.com,
    a name with a github or gitlab label, $GH_HOST, $GITLAB_HOST, a host in `[gitlab] roots`,
    or the push remote's host. For any other dotted first segment of `--repo A/B/C`,
    repo_of asks gh and glab once (probe_forge); if neither is logged in to it, it is part
    of a GitLab slug. (gh's and glab's config files are not read: their location and
    format vary by OS and version.)"""
    host = host.lower()
    named = {"github.com", "gitlab.com", *(bare_host(env[k]) for k in ("GH_HOST", "GITLAB_HOST") if env.get(k))}
    named |= root_hosts(roots)
    return host in named or named_forge(host) is not None or (here is not None and host == here.host)


def repo_of(repo: str | None, forced: str | None = None, path: str | Path = ".", env: Mapping[str, str] | None = None,
            roots: Sequence[str] | None = None) -> Repo:
    """The repo that a command acts on. See the top of this file.

    With `repo` (SLUG or HOST/SLUG, the host being a known one: see known_host)
    the checkout does not matter, except that a
    bare SLUG in a GitLab checkout takes the checkout's host. With forced ==
    "gitlab" in a checkout of another forge, a bare SLUG is on gitlab.com, not on
    the checkout's host. Without it: GitHub asks gh, GitLab uses the push remote."""
    env = os.environ if env is None else env
    roots = gitlab_roots(path, env) if roots is None else roots
    try:
        here: Repo | None = detect(path, forced, roots)
        why = None
    except ForgeError as error:
        here, why = None, error
    if repo:
        parts = repo.split("/")
        # HOST/SLUG, as gh and glab write it. A GitHub slug has two parts, so with
        # --forge github any dotted first part is a host; otherwise it must be a known
        # one, or one that gh or glab (just glab with --forge gitlab) is logged in to.
        probed = None
        is_host = len(parts) > 2 and "." in parts[0]
        if is_host and not (forced == "github" or known_host(parts[0], env, here, roots)):
            probed = probe_forge(parts[0].lower(), forced)
            is_host = probed is not None
        if is_host:
            host, repo = parts[0].lower(), "/".join(parts[1:])
            if not forced:  # $GH_HOST, $GITLAB_HOST and the push remote already say which forge
                own = {bare_host(env.get(k, "")): kind for k, kind in (("GH_HOST", "github"), ("GITLAB_HOST", "gitlab"))}
                own.update({h: "gitlab" for h in root_hosts(roots)})
                if here is not None:
                    own[here.host] = here.forge
                forced = own.get(host)
            host, repo = strip_root(host, repo, roots)
            return Repo(forced or probed or forge_of(host), host, repo)
        if here and here.forge == "gitlab" and (forced is None or detected_forge_is(here.host, "gitlab")):
            return Repo("gitlab", here.host, repo)
        if forced == "gitlab":
            return Repo("gitlab", "gitlab.com", repo)
        host = (env.get("GH_HOST") or "github.com").lower()
        return Repo("github", host, repo)
    if here and here.forge == "gitlab":
        return here
    if here is None and not env.get("GH_REPO"):
        raise UsageError(f"no --repo given and the current directory has no GitHub or GitLab repo ({why})")
    try:
        return gh_repo(path, env)
    except ToolMissing:
        if here is None:
            raise UsageError("no --repo given and gh is not installed or not on PATH")
        return here
    except ForgeError as error:
        raise UsageError(f"no --repo given and gh cannot tell which repo this is ({error}). Pass --repo or run `gh repo set-default`.")


def locate(raw: str, repo: str | None = None, forced: str | None = None, path: str | Path = ".") -> tuple[Forge, int]:
    """The forge client and change request number for a number or URL. `repo` is
    SLUG or HOST/SLUG. Without it the repo comes from the URL, or from the push
    remote of `path`."""
    roots = gitlab_roots(path)
    url = parse_url(raw, roots)
    number = re.fullmatch(r"[#!]?(\d+)", raw.strip())
    if url:
        found, num = url
        if repo:
            found = Repo(found.forge, found.host, repo)
    elif number:
        num, found = int(number.group(1)), None
    else:
        raise UsageError(f"'{raw}' is not a PR number or PR URL")
    if num <= 0:
        raise UsageError(f"'{raw}' is not a valid PR number")
    if found is None:
        found = repo_of(repo, forced, path, roots=roots)
    check_slug(found)
    return connect(found), num


# --- GitHub -----------------------------------------------------------------


def person(node: Json) -> tuple[str, bool]:
    author = node.get("author") or {}
    return author.get("login") or "ghost", author.get("__typename") == "Bot"


def github_comment(node: Json) -> Json:
    login, bot = person(node)
    return {
        "id": node["id"], "url": node["url"], "body": node.get("body") or "",
        "author": login, "bot": bot, "created": node.get("createdAt"),
    }


class Forge:
    """The operations that pr-wait and the skills need. GitHub and GitLab fill them in."""

    label = ""
    word = "change request"

    def __init__(self, repo: Repo) -> None:
        self.repo, self.host, self.slug = repo, repo.host, repo.slug

    def exists(self, number: int) -> None:
        """Raise ForgeError if the change request cannot be read."""
        raise NotImplementedError

    def view(self, number: int, fallback: bool = True) -> Json:
        raise NotImplementedError

    def checks(self, number: int, head: str | None = None, fallback: bool = False) -> dict[str, Json]:
        raise NotImplementedError

    def required_checks(self, base: str) -> set[str]:
        return set()

    def files(self, number: int) -> list[str]:
        raise NotImplementedError

    def compare(self, old: str, new: str) -> list[str]:
        """Files that commits in old...new touch."""
        raise NotImplementedError

    def behind_by(self, base_sha: str, head: str) -> int | None:
        """How many commits head is behind base_sha, or None if unknown."""
        raise NotImplementedError

    def create(self, title: str, body: str, base: str | None, head: str | None, draft: bool) -> str:
        raise NotImplementedError

    def comment(self, number: int, body: str, thread: str | None = None) -> str:
        raise NotImplementedError

    def resolve(self, number: int, thread: str) -> None:
        raise NotImplementedError

    def rate(self) -> Json:
        raise NotImplementedError

    def touched(self, number: int) -> Json:
        """Files that base commits touched since the head, and that this change request touches too."""
        cr = self.view(number)
        moved = self.compare(cr["head"], cr["base_sha"]) if cr.get("base_sha") else []
        return {"files": sorted(set(self.files(number)).intersection(moved)), "base_sha": cr.get("base_sha")}


class GitHub(Forge):
    label = "GitHub"
    word = "PR"

    @property
    def target(self) -> str:
        """HOST/OWNER/NAME for `-R`. Always with the host, so that `gh pr` and
        `gh api --hostname` use the same host whatever $GH_HOST says."""
        return f"{self.host}/{self.slug}"

    def api(self, args: list[str], allow: tuple[int, ...] = (0,), input_text: str | None = None) -> subprocess.CompletedProcess[str]:
        return run(["gh", "api", "--hostname", self.host, *args], allow, input_text)

    def graphql(self, query: str, **fields: Any) -> Json:
        args = ["graphql", "-f", f"query={query}"]
        for key, value in fields.items():
            args += ["-F" if isinstance(value, int) else "-f", f"{key}={value}"]
        return json.loads(self.api(args).stdout)["data"]

    def exists(self, number: int) -> None:
        run(["gh", "pr", "view", str(number), "-R", self.target, "--json", "number"])

    def view(self, number: int, fallback: bool = True) -> Json:
        owner, name = self.slug.split("/")
        try:
            data = self.graphql(QUERY, owner=owner, name=name, number=number)
        except ForgeError as error:
            if fallback and RATE_LIMITED.search(str(error)):
                log(f"GraphQL limit reached; reading #{number} through REST (no comments or threads)")
                return self.view_rest(number)
            raise
        pr = data["repository"]["pullRequest"]
        threads = []
        for node in pr["reviewThreads"]["nodes"]:
            comments = [github_comment(c) for c in node["comments"]["nodes"]]
            threads.append({
                "id": node.get("id"), "path": node["path"], "line": node["line"],
                "resolved": node["isResolved"], "comments": comments,
            })
        reviews = []
        for node in pr["reviews"]["nodes"]:
            review = github_comment(node)
            review.update(state=node["state"].lower(), commit=(node.get("commit") or {}).get("oid"))
            reviews.append(review)
        merge_state = pr["mergeStateStatus"]
        cr = {
            "number": number, "url": pr["url"], "title": pr.get("title"),
            "author": (pr.get("author") or {}).get("login") or "ghost", "viewer": data["viewer"]["login"],
            "state": pr["state"].lower(), "head": pr["headRefOid"], "base": pr["baseRefName"],
            "head_ref": pr.get("headRefName"),
            "head_repo": f"{self.host}/{pr['headRepository']['nameWithOwner']}" if pr.get("headRepository") else None,
            "is_cross_repo": bool(pr.get("isCrossRepository")),
            "auto_merge": pr.get("autoMergeRequest") is not None, "draft": bool(pr.get("isDraft")),
            "base_sha": ((pr.get("baseRef") or {}).get("target") or {}).get("oid"),
            "merge_state": merge_state, "mergeability": MERGEABILITY.get(merge_state, "unknown"),
            "comments": [github_comment(c) for c in pr["comments"]["nodes"]],
            "reviews": reviews, "threads": threads,
            "unresolved": [t["comments"][0]["url"] for t in threads if not t["resolved"] and t["comments"]],
            "partial": False,
        }
        cr["cursor"] = newest(cr, None)
        return cr

    def view_rest(self, number: int) -> Json:
        """The REST view of a PR, for when the GraphQL limit is used up. It has no
        comments or threads."""
        pr = json.loads(self.api([f"repos/{self.slug}/pulls/{number}"]).stdout)
        viewer = json.loads(self.api(["user"]).stdout)["login"]
        state = "merged" if pr.get("merged") else pr["state"]
        merge_state = (pr.get("mergeable_state") or "unknown").upper()
        head_repo = (pr["head"].get("repo") or {}).get("full_name")
        base_repo = (pr["base"].get("repo") or {}).get("full_name")
        return {
            "number": number, "url": pr["html_url"], "title": pr.get("title"),
            "author": pr["user"]["login"], "viewer": viewer, "state": state,
            "head": pr["head"]["sha"], "base": pr["base"]["ref"], "base_sha": None,
            "head_ref": pr["head"].get("ref"), "head_repo": f"{self.host}/{head_repo}" if head_repo else None,
            # a deleted fork has no head repo; GraphQL calls that cross-repo too
            "is_cross_repo": not head_repo or bool(base_repo and head_repo.lower() != base_repo.lower()),
            "auto_merge": pr.get("auto_merge") is not None, "draft": bool(pr.get("draft")),
            "merge_state": merge_state, "mergeability": MERGEABILITY.get(merge_state, "unknown"),
            "comments": [], "reviews": [], "threads": [], "unresolved": [], "cursor": None, "partial": True,
        }

    def checks(self, number: int, head: str | None = None, fallback: bool = False) -> dict[str, Json]:
        # gh pr checks exits 8 while checks are pending and 1 when one failed.
        # Those are states, not errors: read the JSON and ignore the exit code.
        try:
            proc = run(
                ["gh", "pr", "checks", str(number), "-R", self.target, "--json", "name,bucket,link,description"],
                allow=(0, 1, 8),
            )
        except ForgeError as error:
            if fallback and head and RATE_LIMITED.search(str(error)):
                return self.check_runs(head)
            raise
        if not proc.stdout.strip():
            if "no checks reported" in proc.stderr:
                return {}
            raise ForgeError(proc.stderr.strip() or f"gh pr checks exited {proc.returncode}", False)
        return collapse(json.loads(proc.stdout))

    def check_runs(self, head: str) -> dict[str, Json]:
        """Check runs of a commit through REST, for when the GraphQL limit is used up."""
        pages = json_stream(self.api([f"repos/{self.slug}/commits/{head}/check-runs", "--paginate"]).stdout)
        data = [run_ for page in pages for run_ in page["check_runs"]]
        rows = []
        for run_ in data:
            if run_["status"] != "completed":
                bucket = "pending"
            else:
                conclusion = run_.get("conclusion") or ""
                bucket = CHECK_RUN_BUCKET.get(conclusion, "fail")
            rows.append({
                "name": run_["name"], "bucket": bucket, "link": run_.get("html_url") or "",
                "description": (run_.get("output") or {}).get("title") or "",
            })
        return collapse(rows)

    def required_checks(self, base: str) -> set[str]:
        """Required check names for the base branch, from rulesets and classic branch
        protection. Knowing them up front means a required check that has not started
        yet counts as pending, instead of green by omission."""
        names: set[str] = set()
        for path, read in (
            (f"repos/{self.slug}/rules/branches/{base}", rule_contexts),
            (f"repos/{self.slug}/branches/{base}/protection/required_status_checks", protection_contexts),
        ):
            try:
                names.update(read(json.loads(self.api([path]).stdout)))
            except ForgeError as error:
                # 404 means no protection, 403 that the plan has none (free private repo): both normal
                if not re.search(r"HTTP (403|404)", str(error)):
                    log(f"could not read required checks from {path}: {error}")
        return names

    def files(self, number: int) -> list[str]:
        proc = run(["gh", "pr", "diff", str(number), "-R", self.target, "--name-only"])
        return [line for line in proc.stdout.splitlines() if line]

    def compare(self, old: str, new: str) -> list[str]:
        data = json.loads(self.api([f"repos/{self.slug}/compare/{old}...{new}"]).stdout)
        return [f["filename"] for f in data.get("files", [])]

    def behind_by(self, base_sha: str, head: str) -> int | None:
        data = json.loads(self.api([f"repos/{self.slug}/compare/{base_sha}...{head}"]).stdout)
        return data.get("behind_by")

    def create(self, title: str, body: str, base: str | None, head: str | None, draft: bool) -> str:
        args = ["gh", "pr", "create", "-R", self.target, "--title", title, "--body-file", "-"]
        args += ["--base", base] if base else []
        args += ["--head", head] if head else []
        args += ["--draft"] if draft else []
        return run(args, input_text=body).stdout.strip().splitlines()[-1]

    def comment(self, number: int, body: str, thread: str | None = None) -> str:
        if thread:
            data = self.graphql(REPLY_MUTATION, thread=thread, body=body)
            return data["addPullRequestReviewThreadReply"]["comment"]["url"]
        proc = run(["gh", "pr", "comment", str(number), "-R", self.target, "--body-file", "-"], input_text=body)
        return proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else ""

    def resolve(self, number: int, thread: str) -> None:
        self.graphql(RESOLVE_MUTATION, thread=thread)

    def rate(self) -> Json:
        resources = json.loads(self.api(["rate_limit"]).stdout)["resources"]
        return {"forge": "github", "host": self.host, "graphql": resources["graphql"], "rest": resources["core"]}


def collapse(rows: list[Json]) -> dict[str, Json]:
    """Checks by name. Duplicate names (push and pull_request runs of one job)
    collapse to the worst bucket."""
    checks: dict[str, Json] = {}
    for row in rows:
        current = checks.get(row["name"])
        if current is None or RANK.get(row["bucket"], 2) > RANK.get(current["bucket"], 2):
            checks[row["name"]] = row
    return checks


def rule_contexts(rules: Any) -> list[str]:
    return [
        check["context"]
        for rule in rules or []
        if rule.get("type") == "required_status_checks"
        for check in (rule.get("parameters") or {}).get("required_status_checks", [])
    ]


def protection_contexts(data: Json) -> list[str]:
    return list(data.get("contexts") or []) + [c["context"] for c in data.get("checks") or []]


# --- GitLab -----------------------------------------------------------------


class GitLab(Forge):
    label = "GitLab"
    word = "MR"

    def __init__(self, repo: Repo) -> None:
        super().__init__(repo)
        self.viewer: str | None = None

    @property
    def project(self) -> str:
        return f"projects/{quote(self.slug, safe='')}"

    def api(
        self, path: str, method: str = "GET", body: Json | None = None, paginate: bool = False,
        allow: tuple[int, ...] = (0,), include: bool = False, retry: bool = True,
        final_429: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        args = ["glab", "api", "--hostname", self.host, path]
        args += ["-X", method] if method != "GET" else []
        args += ["--paginate"] if paginate else []
        args += ["--include"] if include else []
        if body is not None:
            args += ["--input", "-", "-H", "Content-Type: application/json"]
        return run(args, allow, json.dumps(body) if body is not None else None,
                   retry=retry, final_429=final_429)

    def get(self, path: str, paginate: bool = False) -> Any:
        if paginate:
            path += ("&" if "?" in path else "?") + "per_page=100"
        return json_values(self.api(path, paginate=paginate).stdout)

    def whoami(self) -> str:
        if self.viewer is None:
            self.viewer = self.get("user")["username"]
        return self.viewer

    def mr(self, number: int) -> str:
        return f"{self.project}/merge_requests/{number}"

    def exists(self, number: int) -> None:
        self.get(self.mr(number))

    def view(self, number: int, fallback: bool = True) -> Json:
        mr = self.get(self.mr(number))
        discussions = self.get(f"{self.mr(number)}/discussions", paginate=True)
        base = self.get(f"{self.project}/repository/branches/{quote(mr['target_branch'], safe='')}")
        comments: list[Json] = []
        threads: list[Json] = []
        for discussion in discussions:
            notes = [n for n in discussion["notes"] if not n.get("system")]
            if not notes:
                continue
            converted = [gitlab_comment(n, mr["web_url"]) for n in notes]
            if discussion.get("individual_note"):
                comments.append(converted[0])
                continue
            position = notes[0].get("position") or {}
            resolvable = [n for n in notes if n.get("resolvable")]
            threads.append({
                "id": discussion["id"], "path": position.get("new_path") or position.get("old_path"),
                "line": position.get("new_line") or position.get("old_line"),
                "resolved": all(n.get("resolved") for n in resolvable), "comments": converted,
            })
        merge_state = GITLAB_MERGE_STATE.get(mr.get("detailed_merge_status") or "", "BLOCKED")
        if mr.get("has_conflicts"):
            merge_state = "DIRTY"
        source_id, target_id = mr.get("source_project_id"), mr.get("target_project_id")
        cross = bool(source_id and target_id and source_id != target_id)
        head_repo: str | None = f"{self.host}/{self.slug}"
        if cross:
            try:
                head_repo = f"{self.host}/{self.get(f'projects/{source_id}')['path_with_namespace']}"
            except (ForgeError, KeyError, TypeError):
                head_repo = None  # a deleted or private source project
        elif not source_id:
            head_repo = None
        cr = {
            "number": number, "url": mr["web_url"], "title": mr.get("title"),
            "author": mr["author"]["username"], "viewer": self.whoami(),
            "state": {"opened": "open", "locked": "open"}.get(mr["state"], mr["state"]),
            "head": mr["sha"], "base": mr["target_branch"], "base_sha": base["commit"]["id"],
            "head_ref": mr.get("source_branch"), "head_repo": head_repo, "is_cross_repo": cross,
            "auto_merge": bool(mr.get("merge_when_pipeline_succeeds") or mr.get("auto_merge_enabled")),
            "draft": bool(mr.get("draft") or mr.get("work_in_progress")),
            "merge_state": merge_state, "mergeability": MERGEABILITY.get(merge_state, "unknown"),
            "comments": comments, "reviews": self.approvals(number, mr["sha"], mr["web_url"]), "threads": threads,
            "unresolved": [t["comments"][0]["url"] for t in threads if not t["resolved"]],
            "partial": False,
        }
        cr["cursor"] = newest(cr, None)
        return cr

    def checks(self, number: int, head: str | None = None, fallback: bool = False) -> dict[str, Json]:
        """The jobs of the newest pipeline on the head commit. No pipeline yet means no checks."""
        head = head or self.get(self.mr(number))["sha"]
        pipelines = self.get(f"{self.mr(number)}/pipelines")
        pipeline = next((p for p in pipelines if p.get("sha") == head), None)
        if pipeline is None:
            return {}
        # A fork MR's pipeline usually runs in the source project, so ask the project the pipeline names.
        owner = f"projects/{pipeline['project_id']}" if pipeline.get("project_id") else self.project
        rows = []
        for job in self.get(f"{owner}/pipelines/{pipeline['id']}/jobs", paginate=True):
            bucket = job_bucket(job["status"])
            if bucket == "fail" and job.get("allow_failure"):
                bucket = "pass"
            rows.append({"name": job["name"], "bucket": bucket, "link": job.get("web_url") or "", "description": job["status"]})
        # A bridge job triggers a child or downstream pipeline. Its jobs count as
        # checks named `<bridge> / <job>`. One level only.
        bridges = self.get(f"{owner}/pipelines/{pipeline['id']}/bridges", paginate=True)
        for bridge in bridges:
            rows += self.bridge_rows(bridge)
        # External statuses (Jenkins and other CI) are not jobs of the pipeline.
        # The endpoint lists every pipeline on the commit: keep this pipeline's
        # rows (and rows with no pipeline), then the newest row of each name.
        # GitLab also lists each bridge job there as a status: bridge_rows already covers it.
        names = {r["name"] for r in rows} | {b["name"] for b in bridges}
        newest_status: dict[str, Json] = {}
        for status in self.get(f"{owner}/repository/commits/{pipeline['sha']}/statuses", paginate=True):
            if status.get("pipeline_id") not in (None, pipeline["id"]):
                continue
            seen = newest_status.get(status["name"])
            if seen is None or status.get("id", 0) > seen.get("id", 0):
                newest_status[status["name"]] = status
        for status in newest_status.values():
            bucket = job_bucket(status["status"])
            if bucket == "fail" and status.get("allow_failure"):
                bucket = "pass"
            if status["name"] not in names:
                rows.append({
                    "name": status["name"], "bucket": bucket, "link": status.get("target_url") or "",
                    "description": status["status"],
                })
        # A pipeline can fail without a failed job, for example a failed child pipeline.
        if pipeline["status"] in ("failed", "canceled") and not any(r["bucket"] in ("fail", "cancel") for r in rows):
            rows.append({
                "name": "pipeline", "bucket": job_bucket(pipeline["status"]),
                "link": pipeline.get("web_url") or "", "description": pipeline["status"],
            })
        if not rows and pipeline["status"] != "skipped":
            rows.append({
                "name": "pipeline", "bucket": job_bucket(pipeline["status"]),
                "link": pipeline.get("web_url") or "", "description": pipeline["status"],
            })
        return collapse(rows)

    def bridge_rows(self, bridge: Json) -> list[Json]:
        """The checks of one bridge job: its downstream pipeline's jobs, or the
        bridge itself while there is no downstream pipeline (or no job in it) to read."""
        name, link = bridge["name"], bridge.get("web_url") or ""
        down = bridge.get("downstream_pipeline")
        allowed = bool(bridge.get("allow_failure"))
        if not down:
            # Not started yet (created, pending, running) and a success with no pipeline to
            # read read as pending, never as green. A manual bridge reads skipping like any
            # manual job: nobody has run it, so it neither blocks a merge forever nor reads green.
            status = bridge["status"]
            bucket = job_bucket(status)
            if bucket == "pass":
                bucket = "pending"
            elif bucket == "fail" and allowed:
                bucket = "pass"
            return [{"name": name, "bucket": bucket, "link": link, "description": status}]
        rows = []
        try:
            project = f"projects/{down['project_id']}" if down.get("project_id") else self.project
            jobs = self.get(f"{project}/pipelines/{down['id']}/jobs", paginate=True)
        except ForgeError as error:
            if error.transient:
                raise
            jobs = []  # a private downstream project
        for job in jobs:
            bucket = job_bucket(job["status"])
            if bucket == "fail" and (job.get("allow_failure") or allowed):
                bucket = "pass"
            rows.append({
                "name": f"{name} / {job['name']}", "bucket": bucket,
                "link": job.get("web_url") or "", "description": job["status"],
            })
        # A failed pipeline with no failed job of its own failed below this level (a
        # grandchild pipeline): the bridge row carries that.
        failed_below = down["status"] in ("failed", "canceled") and not any(
            r["bucket"] in ("fail", "cancel") for r in rows)
        if not rows or failed_below:
            bucket = job_bucket(down["status"])
            if bucket == "fail" and allowed:
                bucket = "pass"
            rows.append({
                "name": name, "bucket": bucket, "link": down.get("web_url") or link,
                "description": down["status"],
            })
        return rows

    def approvals(self, number: int, head: str, url: str) -> list[Json]:
        """Approvals as the review dicts GitHub gives (state approved)."""
        try:
            data = self.get(f"{self.mr(number)}/approvals")
        except ForgeError as error:
            if error.transient:
                raise
            return []  # approvals are not available on every plan
        entries = data.get("approved_by") or []
        # Approvals can survive a push, and GitLab does not say which commit one covers.
        # An `approved_at` after the head was pushed (its first MR version) means it is on
        # the head. The commit date would not do: it is the committer's clock, not the push.
        # Without either time the commit is unknown (None, never on the head).
        pushed = None
        if any(e.get("approved_at") for e in entries):
            try:
                versions = self.get(f"{self.mr(number)}/versions", paginate=True)
            except ForgeError as error:
                if error.transient:
                    raise
                versions = []
            times = [v["created_at"] for v in versions if v.get("head_commit_sha") == head and v.get("created_at")]
            pushed = min(map(when, times)) if times else None
        reviews = []
        for entry in entries:
            user = entry.get("user") or {}
            login = user.get("username") or "ghost"
            at = entry.get("approved_at")
            on_head = bool(at and pushed is not None and when(at) >= pushed)
            reviews.append({
                # A re-approval has a new time, so it is a new event.
                "id": f"approval-{user.get('id', login)}" + (f"-{at}" if at else ""), "url": url, "body": "",
                "author": login, "bot": bool(user.get("bot")) or bot_like(login), "created": None,
                "state": "approved", "commit": head if on_head else None,
            })
        return reviews

    def files(self, number: int) -> list[str]:
        diffs = self.get(f"{self.mr(number)}/diffs", paginate=True)
        return sorted({d["new_path"] for d in diffs} | {d["old_path"] for d in diffs})

    def compare(self, old: str, new: str) -> list[str]:
        data = self.get(f"{self.project}/repository/compare?from={old}&to={new}")
        diffs = data.get("diffs") or []
        return sorted({d["new_path"] for d in diffs} | {d["old_path"] for d in diffs})

    def behind_by(self, base_sha: str, head: str) -> int | None:
        data = self.get(f"{self.project}/repository/compare?from={head}&to={base_sha}")
        return len(data.get("commits") or [])

    def create(self, title: str, body: str, base: str | None, head: str | None, draft: bool) -> str:
        head = head or git(".", "symbolic-ref", "--short", "-q", "HEAD")
        if not head:
            raise UsageError("no --head given and the checkout is on no branch")
        fields = {
            "source_branch": head, "title": f"Draft: {title}" if draft else title, "description": body,
        }
        if base:
            fields["target_branch"] = base
        else:
            fields["target_branch"] = self.get(self.project)["default_branch"]
        proc = self.api(f"{self.project}/merge_requests", method="POST", body=fields)
        return json.loads(proc.stdout)["web_url"]

    def comment(self, number: int, body: str, thread: str | None = None) -> str:
        path = f"{self.mr(number)}/discussions/{thread}/notes" if thread else f"{self.mr(number)}/notes"
        note = json.loads(self.api(path, method="POST", body={"body": body}).stdout)
        url = self.get(self.mr(number))["web_url"]
        return f"{url}#note_{note['id']}"

    def resolve(self, number: int, thread: str) -> None:
        self.api(f"{self.mr(number)}/discussions/{thread}", method="PUT", body={"resolved": True})

    def rate(self) -> Json:
        """GitLab has no rate-limit endpoint. Its API answers with RateLimit-* headers.
        When the limit is used up the call itself gets a 429 (glab prints the headers
        and exits 1); that is reported as remaining 0, not as an error."""
        proc = self.api(self.project, include=True, allow=(0, 1), final_429=True)
        head = proc.stdout.replace("\r\n", "\n").split("\n\n", 1)[0]
        headers = {
            key.strip().lower(): value.strip()
            for key, _, value in (line.partition(":") for line in head.splitlines())
        }
        if proc.returncode != 0:
            if not is_429(proc):
                lines = proc.stderr.strip().splitlines()
                raise ForgeError(lines[-1] if lines else f"glab exited {proc.returncode}")
            retry_after = int(headers["retry-after"]) if headers.get("retry-after", "").isdigit() else None
            reset = int(headers["ratelimit-reset"]) if headers.get("ratelimit-reset", "").isdigit() else None
            if reset is None and retry_after is not None:
                reset = int(time.time()) + retry_after
            if retry_after is None and reset is not None:
                retry_after = max(0, reset - int(time.time()))
            limit = headers.get("ratelimit-limit", "")
            return {
                "forge": "gitlab", "host": self.host, "limited": True,
                "limit": int(limit) if limit.isdigit() else None, "remaining": 0,
                "reset": reset, "retry_after": retry_after,
            }
        if "ratelimit-remaining" not in headers:
            return {"forge": "gitlab", "host": self.host, "limited": False}
        return {
            "forge": "gitlab", "host": self.host, "limited": True,
            "limit": int(headers.get("ratelimit-limit", 0)), "remaining": int(headers["ratelimit-remaining"]),
            "reset": int(headers.get("ratelimit-reset", 0)),
        }


def job_bucket(status: str) -> str:
    return GITLAB_JOB_BUCKET.get(status, "pending")


def gitlab_comment(note: Json, mr_url: str) -> Json:
    author = note.get("author") or {}
    login = author.get("username") or "ghost"
    return {
        "id": str(note["id"]), "url": f"{mr_url}#note_{note['id']}", "body": note.get("body") or "",
        "author": login, "bot": bool(author.get("bot")) or bot_like(login), "created": note.get("created_at"),
    }


def connect(repo: Repo) -> Forge:
    return (GitHub if repo.forge == "github" else GitLab)(repo)


# --- command line -----------------------------------------------------------


def use_utf8() -> None:
    """Make stdout and stderr UTF-8. Python on Windows writes the console code
    page (cp1252) to a pipe, and a character outside it, such as an emoji, raises
    UnicodeEncodeError. Characters that still do not encode become `?`."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def read_body(name: str) -> str:
    """A body from a file, or from stdin for `-`. Both are UTF-8. stdin is read as
    bytes because Windows would decode a pipe with the console code page."""
    if name == "-":
        stream = getattr(sys.stdin, "buffer", None)
        if stream is None:
            return sys.stdin.read()
        # Universal newlines: a CRLF body piped from PowerShell becomes LF.
        return io.TextIOWrapper(stream, encoding="utf-8", errors="replace").read()
    return Path(name).read_text(encoding="utf-8")


def command(args: argparse.Namespace) -> Any:
    if args.command in ("create", "rate"):
        repo = repo_of(args.repo, args.forge, args.path)
        check_slug(repo)
        forge, number = connect(repo), 0
    else:
        forge, number = locate(args.cr, args.repo, args.forge, args.path)
    if args.command == "view":
        cr = forge.view(number)
        cr["behind_by"] = behind_by(forge, cr)
        if args.since:
            cr["new_comments"] = new_comments(cr, args.since)
            cr["cursor"] = newest(cr, args.since)
        cr["checks"] = checks_summary(forge, number, cr)
        return cr
    if args.command == "checks":
        return checks_summary(forge, number)
    if args.command == "create":
        return {"url": forge.create(args.title, read_body(args.body_file), args.base, args.head, args.draft)}
    if args.command == "comment":
        return {"url": forge.comment(number, read_body(args.body_file), args.thread)}
    if args.command == "resolve":
        forge.resolve(number, args.thread)
        return {"resolved": args.thread}
    if args.command == "compare":
        if args.old or args.new:
            if not (args.old and args.new):
                raise UsageError("--old and --new go together")
            return {"files": forge.compare(args.old, args.new)}
        return forge.touched(number)
    return forge.rate()


def behind_by(forge: Forge, cr: Json) -> int | None:
    """One extra call: how far the head is behind the base, None when unknown."""
    if cr["state"] != "open" or not cr.get("base_sha"):
        return None
    try:
        return forge.behind_by(cr["base_sha"], cr["head"])
    except ForgeError:
        return None


def checks_summary(forge: Forge, number: int, cr: Json | None = None) -> Json:
    cr = cr or forge.view(number)
    items = forge.checks(number, cr["head"], fallback=True)
    required = forge.required_checks(cr["base"])
    return {
        "state": rollup(items, required), "required": sorted(required),
        "checks": sorted(items.values(), key=lambda c: c["name"]),
    }


def main(argv: Sequence[str] | None = None) -> int:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--repo", help="[HOST/]SLUG (default: the push remote of --path)")
    common.add_argument("--forge", choices=("github", "gitlab"), help="skip detection and use this forge")
    common.add_argument("--path", default=".", help="checkout to detect the repo from (default: .)")
    parser = argparse.ArgumentParser(prog="forge.py", description="GitHub and GitLab change requests, one interface.")
    sub = parser.add_subparsers(dest="command", required=True)
    for name, text in (("view", "state, mergeability, checks, threads, comments"), ("checks", "checks and their roll-up")):
        p = sub.add_parser(name, parents=[common], help=text)
        p.add_argument("cr", help="PR or MR number or URL")
        if name == "view":
            p.add_argument("--since", help="also list comments created after this timestamp")
    p = sub.add_parser("create", parents=[common], help="open a PR or MR")
    p.add_argument("--title", required=True)
    p.add_argument("--body-file", required=True, help="file with the description, or - for stdin")
    p.add_argument("--base", help="target branch (default: the repo default)")
    p.add_argument("--head", help="source branch (default: the current branch)")
    p.add_argument("--draft", action="store_true")
    p = sub.add_parser("comment", parents=[common], help="comment on a PR or MR, or reply to a thread")
    p.add_argument("cr")
    p.add_argument("--body-file", required=True, help="file with the comment, or - for stdin")
    p.add_argument("--thread", help="thread id from `view`, to reply in it")
    p = sub.add_parser("resolve", parents=[common], help="resolve a review thread")
    p.add_argument("cr")
    p.add_argument("thread", help="thread id from `view`")
    p = sub.add_parser("compare", parents=[common], help="files that base commits touched since the head")
    p.add_argument("cr")
    p.add_argument("--old", help="compare OLD...NEW instead")
    p.add_argument("--new")
    sub.add_parser("rate", parents=[common], help="API rate limit left")
    args = parser.parse_args(argv)
    use_utf8()
    try:
        print(json.dumps(command(args), indent=2))
    except UsageError as error:
        print(f"forge: {error}", file=sys.stderr)
        return 2
    except ForgeError as error:
        print(f"forge: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
