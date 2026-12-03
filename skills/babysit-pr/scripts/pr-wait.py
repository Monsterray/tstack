#!/usr/bin/env python3
"""pr-wait: watch one GitHub pull request or GitLab merge request and print one
line per real event.

  pr-wait <pr> [--repo [HOST/]SLUG] [--forge github|gitlab] [--until green|ready|any-change] [--interval 20]

<pr> is a PR or MR number or URL. Without --repo, the repo comes from the URL or
from the current checkout: on GitHub what `gh repo view` resolves ($GH_REPO, or
`gh repo set-default`, which in a fork is the parent repo), on GitLab the push
remote. A bare --repo owner/name means github.com ($GH_HOST if set); write
HOST/owner/name for another host. Stdout carries only events, one
line each, so a monitor (Claude Code's Monitor tool) wakes the agent once per
real event. Progress and errors that do not end the run go to stderr.

--forge is only needed for a self-hosted host whose name does not say GitHub or
GitLab, and that neither `gh` nor `glab` is logged in to.

--until
  green       required checks passed on the current head (every CI check when
              the base branch requires none; on GitLab every job of the
              pipeline gates, because GitLab has no required checks)
  ready      green, Greptile or Macroscope reviewed the current head, and no
              review thread is unresolved (default)
  any-change  stop after the first poll that prints an event

Exit codes
  0  the --until condition is met, or the PR merged
  1  the condition cannot be met without action: a required check failed, the
     branch conflicts with its base, the PR closed, `ready` is blocked by
     unresolved threads or a BEHIND branch, no check appeared for 10 minutes
     (green and ready), or the forge stayed unreachable
  2  bad arguments, unknown PR, or another pr-wait already watches this PR

Events
  - a required check failed (name and link)
  - all checks finished on the head (one summary line)
  - a new comment, review, thread, or thread reply from someone other than the
    PR author or the logged-in user
  - Greptile, Macroscope, or CodeRabbit finished on the head, or a Greptile or
    Macroscope summary changed after that
  - the base branch moved and the new commits touch files in this PR
  - merge state became BEHIND or DIRTY
  - the PR merged or closed

CodeRabbit is advisory: pr-wait reports it but never waits for it. Comment
edits are never events, and top-level comments from CI and deploy bots
(github-actions, Vercel) are skipped, because checks already carry that news.

State lives in $XDG_STATE_HOME/pr-wait, or ~/.local/state/pr-wait, and on
Windows in %LOCALAPPDATA%\\pr-wait. A lock makes a second watcher for the same PR
exit at once. The OS releases the lock when its holder dies, so a dead watcher
never blocks the next one; no pid check or file deletion is involved. A state file lets a
restarted watcher report what arrived while no watcher ran. The first run for a
PR records what already exists and reports only what comes after.

The forge calls live in skills/_lib/forge.py. GitLab MRs use the same events and
exit codes.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import re
import sys
import time
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any, NoReturn

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "_lib"))

try:
    import forge as forge_lib  # noqa: E402
except ImportError:
    # Fatal messages go to stdout, like fail(), so a monitor shows why it stopped.
    print("pr-wait: cannot import forge.py. Install skills/_lib next to the skill folders.", flush=True)
    sys.exit(2)

GATING_BOTS = ("greptile", "macroscope")
ADVISORY_BOTS = ("coderabbit",)
# CI and deploy bots report through checks. Their PR comments are status reports.
STATUS_BOTS = ("github-actions", "vercel", "netlify", "railway", "cloudflare")
# A state file older than this describes an old session. Start a fresh baseline
# instead of replaying hours of comments as new events.
STALE_STATE_SECONDS = 6 * 3600
MAX_FAILED_POLLS = 10
NO_CHECKS_SECONDS = 600  # a PR with no checks at all for this long has no CI
FAILED = ("fail", "cancel")
# On Windows the lock is a one-byte range far past the pid, so the pid stays readable.
LOCK_OFFSET = 1 << 20

Json = dict[str, Any]


def log(message: str) -> None:
    print(f"pr-wait: {message}", file=sys.stderr, flush=True)


def fail(message: str, code: int = 2) -> NoReturn:
    # Fatal messages go to stdout so a monitor shows the agent why it stopped.
    print(f"pr-wait: {message}", flush=True)
    sys.exit(code)


def bot_name(text: str | None) -> str | None:
    """Which review bot a login or check name belongs to, if any."""
    lowered = (text or "").lower()
    return next((bot for bot in GATING_BOTS + ADVISORY_BOTS if bot in lowered), None)


def plain(body: str) -> str:
    body = re.sub(r"<!--.*?-->", " ", body or "", flags=re.DOTALL)
    return html.unescape(re.sub(r"<[^>]+>", " ", body))


def snippet(body: str, limit: int = 100) -> str:
    text = re.sub(r"\s+", " ", plain(body)).strip()
    return text if len(text) <= limit else text[: limit - 3] + "..."


def verdict(body: str) -> str:
    """The verdict line of a bot summary (Macroscope, Greptile), if it has one."""
    for line in plain(body).splitlines():
        if re.search(r"verdict|confidence score", line, re.IGNORECASE):
            return snippet(line.replace("*", ""), 80)
    return ""


def digest(body: str) -> str:
    return hashlib.sha1(re.sub(r"\s+", " ", plain(body)).encode()).hexdigest()[:12]


def parse_target(raw: str | None, repo: str | None, forced: str | None = None) -> tuple[forge_lib.Forge, int]:
    if raw is None or not raw.strip():
        fail("missing PR number. Did a variable expand to nothing? Usage: pr-wait <pr> [--repo owner/name]")
    try:
        client, pr = forge_lib.locate(raw, repo, forced)
    except forge_lib.UsageError as error:
        fail(str(error))
    try:
        client.exists(pr)
    except forge_lib.ForgeError as error:
        if not error.transient:  # a transient failure is retried by the poll loop
            fail(f"cannot read {client.slug}#{pr}: {error}")
    return client, pr


# --- state and lock ---------------------------------------------------------


def state_dir(env: Mapping[str, str] | None = None, windows: bool | None = None, home: Path | None = None) -> Path:
    """Where state and lock files live. Windows: %LOCALAPPDATA%\\pr-wait. Elsewhere
    $XDG_STATE_HOME/pr-wait if that is an absolute path, else ~/.local/state/pr-wait."""
    env = os.environ if env is None else env
    windows = sys.platform == "win32" if windows is None else windows
    home = Path.home() if home is None else home
    if windows:
        base = env.get("LOCALAPPDATA")
        return (Path(base) if base else home / "AppData" / "Local") / "pr-wait"
    xdg = env.get("XDG_STATE_HOME")
    if xdg and PurePosixPath(xdg).is_absolute():
        return Path(xdg) / "pr-wait"
    return home / ".local" / "state" / "pr-wait"


def state_key(client: forge_lib.Forge, pr: int) -> str:
    """A file name for one PR. github.com keeps the plain owner__name form."""
    slug = client.slug.replace("/", "__")
    if client.host != "github.com":
        slug = f"{client.host.replace(':', '_')}__{slug}"
    return f"{slug}__{pr}"


def try_lock(fd: int) -> bool:
    """Take the exclusive lock on an open file without waiting. False if another process holds it."""
    if sys.platform == "win32":
        import msvcrt

        os.lseek(fd, LOCK_OFFSET, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        finally:
            os.lseek(fd, 0, os.SEEK_SET)
        return True
    import fcntl

    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


def pid_alive(pid: int) -> bool:
    """Whether a process with this pid exists. os.kill(pid, 0) on Windows would
    terminate it, so Windows asks the process handle."""
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes

        kernel = ctypes.windll.kernel32
        kernel.OpenProcess.restype = ctypes.c_void_p
        handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            return bool(kernel.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code))) and code.value == 259
        finally:
            kernel.CloseHandle(ctypes.c_void_p(handle))
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def lock(path: Path, label: str) -> Any:
    """Hold a per-PR lock for the life of the process. The OS drops the lock when
    the holder exits or dies, so a held lock always means a live holder, and a
    pid left in the file by a dead holder is stale: the next holder overwrites
    it. The file is never deleted, because a watcher that deleted it could lock
    a new file while another still holds the old one. The file holds the pid of
    the holder, which can be missing for a moment after the lock is taken."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = os.fdopen(os.open(path, os.O_RDWR | os.O_CREAT), "r+")
    if try_lock(handle.fileno()):
        handle.seek(0)
        handle.truncate()
        handle.write(str(os.getpid()))
        handle.flush()
        return handle
    handle.seek(0)
    text = handle.read().strip()
    handle.close()
    if not (text.isdigit() and pid_alive(int(text))):
        # The holder has not written its pid yet, and the file names a dead one.
        fail(f"another pr-wait for {label} is starting, so this watcher exits. Retry in a few seconds.")
    stop = f"taskkill /PID {text}" if sys.platform == "win32" else f"kill {text}"
    fail(
        f"pid {text} already watches {label}, so this watcher exits to avoid "
        f"duplicate events. If no events reach you from it, run `{stop}` and start again."
    )


# --- watcher ----------------------------------------------------------------


class Watcher:
    def __init__(self, forge: forge_lib.Forge, pr: int, until: str, interval: int, directory: Path) -> None:
        self.forge, self.pr, self.until, self.interval = forge, pr, until, interval
        self.repo = forge.slug
        self.path = directory / f"{state_key(forge, pr)}.json"
        state = self.load()
        # First run for this PR: record what exists and report nothing.
        self.baseline = state is None
        self.state: Json = state or {"reported": [], "summaries": {}, "base_oid": None, "merge_state": None}
        self.reported: set[str] = set(self.state["reported"])
        self.printed: set[str] = set()
        self.events = 0
        self.required: set[str] | None = None
        self.prev_snapshot: list[tuple[str, str]] | None = None
        self.empty_since: float | None = None
        self.empty_head = ""
        self.pr_files: dict[str, set[str]] = {}

    def load(self) -> Json | None:
        try:
            if time.time() - self.path.stat().st_mtime > STALE_STATE_SECONDS:
                return None
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def save(self) -> None:
        self.state["reported"] = sorted(self.reported)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state), encoding="utf-8")
        tmp.replace(self.path)

    def say(self, line: str) -> None:
        if line not in self.printed:
            self.printed.add(line)
            print(f"#{self.pr} {line}", flush=True)

    def emit(self, key: str, line: str) -> None:
        """Print an event once per PR, across restarts."""
        if key in self.reported:
            return
        self.reported.add(key)
        if not self.baseline:
            self.events += 1
            self.say(line)

    def finish(self, code: int, lines: Sequence[str] = ()) -> NoReturn:
        for line in lines:
            self.say(line)
        self.save()
        sys.exit(code)

    def base_overlap(self, head: str, old: str, new: str) -> list[str]:
        """Files this PR touches that the new base commits also touch."""
        try:
            if head not in self.pr_files:
                self.pr_files[head] = set(self.forge.files(self.pr))
            moved = self.forge.compare(old, new)
        except forge_lib.ForgeError as error:
            log(f"could not compare base commits: {error}")
            return []
        return sorted(self.pr_files[head].intersection(moved))

    def behind(self, base: str, base_oid: str | None, head: str) -> str:
        """How far the head is behind its base, for the green and ready lines."""
        if not base_oid:
            return ""
        try:
            count = self.forge.behind_by(base_oid, head)
        except forge_lib.ForgeError:
            return ""
        if count is None:
            return ""
        return f"; {count} commit{'' if count == 1 else 's'} behind {base}"

    def poll(self) -> None:
        pr = self.forge.view(self.pr, fallback=False)
        if pr["state"] == "merged":
            self.finish(0, [f"merged: {pr['url']}"])
        if pr["state"] == "closed":
            self.finish(1, [f"closed without merging: {pr['url']}"])

        base = pr["base"]
        if self.required is None:
            self.required = self.forge.required_checks(base)
            gate = ", ".join(sorted(self.required)) or "none set, so every CI check gates"
            log(f"watching {self.repo}#{self.pr} until {self.until}; required checks: {gate}")
        head = pr["head"]
        checks = self.forge.checks(self.pr, head)
        short = head[:7]
        mine = {pr["author"], pr["viewer"]}
        comments = pr["comments"]
        reviews = pr["reviews"]
        threads = pr["threads"]
        self.events = 0

        # Required checks. With no required checks configured, every CI check
        # gates except the review bots' own checks.
        gate = self.required or {name for name in checks if not bot_name(name)}
        label = "required check" if self.required else "check"
        # The no-CI timer runs while no gating check exists on this head. Review
        # bot checks do not count, and a new head starts the window again.
        if any(name in checks for name in gate):
            self.empty_since = None
        elif self.empty_since is None or self.empty_head != head:
            self.empty_since = time.monotonic()
        self.empty_head = head

        def bucket(name: str) -> str:
            return checks[name]["bucket"] if name in checks else "pending"

        fail_lines: list[str] = []
        for name in sorted(gate):
            if bucket(name) in FAILED:
                link = checks[name]["link"]
                fail_lines.append(f"{label} failed: {name} {link}")
                self.emit(f"fail:{head}:{name}:{link}", fail_lines[-1])
        watched = {name: c for name, c in checks.items() if bot_name(name) not in ADVISORY_BOTS}
        gate_done = bool(gate) and all(bucket(n) != "pending" for n in gate)
        all_done = gate_done and all(c["bucket"] != "pending" for c in watched.values())
        # Checks appear a few seconds after a push. Two identical polls in a row
        # guard against calling a half-registered set of checks finished.
        snapshot = sorted((name, c["bucket"]) for name, c in watched.items())
        stable = snapshot == self.prev_snapshot
        self.prev_snapshot = snapshot
        green = gate_done and stable and not fail_lines

        # People and bots talking. Edits are never events.
        for comment in comments:
            login = comment["author"]
            if login in mine or bot_name(login) or (comment["bot"] and any(b in login for b in STATUS_BOTS)):
                continue
            self.emit(f"c:{comment['id']}", f"comment from {login}: {snippet(comment['body'])} {comment['url']}")
        for review in reviews:
            login = review["author"]
            if login in mine or review["bot"]:
                continue
            if review["state"] in ("approved", "changes_requested") or review["body"].strip():
                state = review["state"].replace("_", " ")
                self.emit(f"c:{review['id']}", f"review from {login} ({state}): {snippet(review['body'])} {review['url']}")
        unresolved: list[str] = pr["unresolved"]
        for thread in threads:
            nodes = thread["comments"]
            path = thread["path"] or "the discussion"
            where = f"{path}:{thread['line']}" if thread["line"] else path
            for index, comment in enumerate(nodes):
                login = comment["author"]
                if login in mine:
                    continue
                kind = "new thread" if index == 0 else "thread reply"
                self.emit(f"c:{comment['id']}", f"{kind} from {login} on {where}: {snippet(comment['body'])} {comment['url']}")

        # Review bots on the current head. A bot with checks is done when they
        # finish. Otherwise it is done once it reviews the head commit or its
        # summary names the head.
        bot_status: dict[str, str] = {}
        reviewed: list[str] = []
        for bot in GATING_BOTS + ADVISORY_BOTS:
            own_checks = {name: c for name, c in checks.items() if bot_name(name) == bot}
            summaries = [c for c in comments if bot_name(c["author"]) == bot]
            own_reviews = [r for r in reviews if bot_name(r["author"]) == bot]
            on_head = any(r.get("commit") == head for r in own_reviews)
            if own_checks:
                done = all(c["bucket"] != "pending" for c in own_checks.values())
            else:
                done = on_head or any(short in s["body"] for s in summaries)
            seen = bool(own_checks or summaries or own_reviews)
            if bot in ADVISORY_BOTS and own_checks:
                desc = next(iter(own_checks.values()))
                bot_status[bot] = f"{bot} {desc['description'] or desc['bucket']} (advisory)"
            elif seen:
                bot_status[bot] = f"{bot} {'done' if done else 'pending'}{' (advisory)' if bot in ADVISORY_BOTS else ''}"
            key = f"bot:{bot}:{head}"
            was_done = key in self.reported
            if done:
                if bot in GATING_BOTS:
                    reviewed.append(bot)
                failed = [name for name, c in own_checks.items() if c["bucket"] in FAILED]
                detail = "; ".join(filter(None, [
                    next((v for v in map(verdict, (s["body"] for s in summaries)) if v), ""),
                    f"failed: {', '.join(failed)}" if failed else "",
                ]))
                tag = " (advisory, not waited on)" if bot in ADVISORY_BOTS else ""
                self.emit(key, f"{bot} finished on {short}{': ' + detail if detail else ''}{tag}")
            if bot in GATING_BOTS:
                for s in summaries:
                    new, old = digest(s["body"]), self.state["summaries"].get(s["id"])
                    self.state["summaries"][s["id"]] = new
                    if was_done and old and old != new:
                        text = verdict(s["body"]) or snippet(s["body"])
                        self.emit(f"summary:{s['id']}:{new}", f"{bot} summary changed on {short}: {text} {s['url']}")

        # Base branch and merge state.
        base_oid = pr["base_sha"]
        old_base = self.state["base_oid"]
        if base_oid and old_base and base_oid != old_base and not self.baseline:
            touched = self.base_overlap(head, old_base, base_oid)
            if touched:
                more = f" and {len(touched) - 5} more" if len(touched) > 5 else ""
                self.emit(
                    f"base:{base_oid}",
                    f"{base} moved to {base_oid[:7]} and touches files in this PR: {', '.join(touched[:5])}{more}",
                )
        if base_oid:
            self.state["base_oid"] = base_oid
        merge_state = pr["merge_state"]
        dirty_line = f"merge state is DIRTY: the branch conflicts with {base}, rebase it"
        behind_line = f"merge state is BEHIND: update the branch from {base} before merging"
        if merge_state != "UNKNOWN":
            if merge_state in ("BEHIND", "DIRTY") and self.state["merge_state"] != merge_state:
                line = dirty_line if merge_state == "DIRTY" else behind_line
                self.emit(f"merge:{merge_state}:{head}:{base_oid}", line)
            self.state["merge_state"] = merge_state

        # One summary line per head once all checks finish.
        counts: dict[str, int] = {}
        for c in watched.values():
            counts[c["bucket"]] = counts.get(c["bucket"], 0) + 1
        failed_names = sorted(name for name, c in watched.items() if c["bucket"] in FAILED)
        parts = [
            ", ".join(f"{n} {b}" for b, n in sorted(counts.items()))
            + (f" ({', '.join(failed_names)})" if failed_names else ""),
            f"required {sum(bucket(n) in ('pass', 'skipping') for n in self.required)}/{len(self.required)} green"
            if self.required
            else "",
            ", ".join(bot_status[b] for b in GATING_BOTS + ADVISORY_BOTS if b in bot_status)
            or "no Greptile or Macroscope yet",
            f"{len(unresolved)} unresolved threads",
            f"merge state {merge_state}",
        ]
        summary = "; ".join(p for p in parts if p)
        checks_key = f"checks:{head}"

        # Decide whether to stop. A green or ready line carries the same summary
        # as the checks line, so it marks that event as reported.
        if self.until != "any-change":
            if merge_state == "DIRTY":
                self.finish(1, [dirty_line])
            if fail_lines:
                self.finish(1, fail_lines)
            if self.empty_since is not None and time.monotonic() - self.empty_since >= NO_CHECKS_SECONDS:
                self.finish(1, [f"no checks on {short} after {NO_CHECKS_SECONDS // 60} minutes: this {self.forge.word} has no CI, so --until {self.until} cannot be met"])
            if green and self.until == "green":
                self.reported.add(checks_key)
                self.finish(0, [f"green on {short}: {summary}{self.behind(base, base_oid, head)}"])
            # ready waits for Greptile or Macroscope, never for CodeRabbit.
            if green and reviewed:
                if unresolved:
                    self.finish(1, [f"blocked by {len(unresolved)} unresolved threads on {short}: {' '.join(unresolved)}"])
                if merge_state == "BEHIND":
                    self.finish(1, [behind_line])
                self.reported.add(checks_key)
                self.finish(0, [f"ready on {short}: {summary}{self.behind(base, base_oid, head)}"])
        if all_done and (stable or self.baseline):
            self.emit(checks_key, f"checks finished on {short}: {summary}")
        if self.until == "any-change" and self.events:
            self.finish(0)

    def run(self) -> NoReturn:
        failures = 0
        while True:
            try:
                self.poll()
                failures = 0
            except forge_lib.ForgeError as error:
                if not error.transient:
                    self.finish(1, [f"pr-wait stopped: {error}"])
                failures += 1
                log(f"poll failed ({failures}/{MAX_FAILED_POLLS}): {error}")
                if failures >= MAX_FAILED_POLLS:
                    self.finish(1, [f"pr-wait stopped: {self.forge.label} unreachable for {failures} polls: {error}"])
            else:
                self.save()
                if self.baseline:
                    log(f"baseline recorded for {self.repo}#{self.pr}; reporting only new events")
                self.baseline = False
            time.sleep(self.interval)


def main() -> None:
    parser = argparse.ArgumentParser(prog="pr-wait", description="Watch a GitHub PR or GitLab MR and print one line per real event.")
    parser.add_argument("pr", nargs="?", help="PR or MR number or URL")
    parser.add_argument("--repo", help="[HOST/]SLUG (default: from the URL or the current checkout)")
    parser.add_argument("--forge", choices=("github", "gitlab"), help="skip detection and use this forge")
    parser.add_argument("--until", choices=("green", "ready", "any-change"), default="ready")
    parser.add_argument("--interval", type=int, default=20, help="seconds between polls (default 20, min 5)")
    args = parser.parse_args()
    client, pr = parse_target(args.pr, args.repo, args.forge)
    directory = state_dir()
    _lock = lock(directory / f"{state_key(client, pr)}.lock", f"{client.slug}#{pr}")
    Watcher(client, pr, args.until, max(args.interval, 5), directory).run()


if __name__ == "__main__":
    # A monitor reads stdout through a pipe. Python on Windows would encode it
    # with the console code page, and an emoji in a comment would crash the run.
    forge_lib.use_utf8()
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
