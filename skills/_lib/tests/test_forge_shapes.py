"""Tests for what live GitHub and GitLab servers and the real gh and glab send:
newlines on stdin, header blocks, paginated output, error lines, commit statuses.
The `real_*` fixtures are real responses with the names scrubbed."""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import fakes  # noqa: E402
import forge  # noqa: E402
from fakes import Cli, fixture, fixture_json, reply  # noqa: E402
from test_forge import BASE_SHA, SHA, Quiet, api, github, github_cli, glab, gitlab, gitlab_cli  # noqa: E402

REAL = forge.GitLab(forge.Repo("gitlab", "gitlab.example.com", "alice/tstack-sandbox"))
PROJECT = "projects/alice%2Ftstack-sandbox"
REAL_HEAD = "7b3e1633e6c5cdec178f49fe4cef26b9995a38c8"
REAL_BASE = "dcf8e93d28c1e16f3c49b5e601b8b6c3ef3ce1bd"


def real_headers(text: str) -> str:
    """The layout glab prints with --include: the status line ends with LF, every
    header with CRLF, and the blank line is CRLF. (The fixture is stored with LF.)"""
    head, _, body = text.partition("\n\n")
    status, _, headers = head.partition("\n")
    return status + "\n" + "\r\n".join(headers.split("\n")) + "\r\n\r\n" + body


def real_gitlab_cli(jobs: str | None = None, statuses: str | None = None) -> Cli:
    cli = Cli()
    cli.on(glab(f"{PROJECT}/merge_requests/1"), reply(fixture("gitlab/real_mr.json")))
    cli.on(glab(f"{PROJECT}/merge_requests/1/discussions?per_page=100"), reply(fixture("gitlab/real_discussions.json")))
    cli.on(glab(f"{PROJECT}/merge_requests/1/pipelines"), reply(fixture("gitlab/real_pipelines.json")))
    cli.on(glab(f"{PROJECT}/merge_requests/1/approvals"), reply(fixture("gitlab/real_approvals.json")))
    cli.on(glab(f"{PROJECT}/repository/branches/main"), reply(fixture("gitlab/real_branch.json")))
    cli.on(
        glab(f"{PROJECT}/repository/compare?from={REAL_HEAD}&to={REAL_BASE}"), reply(fixture("gitlab/real_compare.json")),
    )
    cli.on(glab("projects/294/pipelines/286/jobs?per_page=100"), reply(jobs or fixture("gitlab/real_jobs.json")))
    cli.on(glab("projects/294/pipelines/286/bridges?per_page=100"), reply("[]"))
    cli.on(glab(f"projects/294/repository/commits/{REAL_HEAD}/statuses?per_page=100"), reply(statuses or "[]"))
    cli.on(glab("user"), reply(fixture("gitlab/real_user.json")))
    return cli


class StdinTests(unittest.TestCase):
    def test_run_sends_lf_bodies_as_utf8_bytes(self) -> None:
        seen: list[object] = []

        def fake(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
            seen.append(kwargs.get("input"))
            return subprocess.CompletedProcess(argv, 0, b"ok\r\n", b"")

        with mock.patch("subprocess.run", fake):
            proc = forge.run(["gh"], input_text="a\nb é\n")
        self.assertEqual(seen, [b"a\nb \xc3\xa9\n"])
        self.assertEqual(proc.stdout, "ok\n")

    def test_the_child_gets_no_carriage_return_on_any_os(self) -> None:
        code = "import sys; print(repr(sys.stdin.buffer.read()))"
        proc = forge.run([sys.executable, "-c", code], input_text="a\nb\n")
        self.assertEqual(proc.stdout.strip(), repr(b"a\nb\n"))

    def test_create_and_comment_bodies_reach_the_child_without_cr(self) -> None:
        cli = Cli().on(("gh", "pr"), reply("https://github.com/acme/widgets/pull/9\n"))
        with fakes.installed(cli):
            github().create("t", "one\ntwo\n", None, None, False)
            github().comment(9, "x\ny\n")
        self.assertEqual(cli.raw_inputs, [b"one\ntwo\n", b"x\ny\n"])

    def test_gitlab_json_bodies_are_bytes_too(self) -> None:
        cli = Cli().on(glab(f"{PROJECT}/merge_requests/1/notes", "-X", "POST"), reply('{"id": 5}'))
        cli.on(glab(f"{PROJECT}/merge_requests/1"), reply(fixture("gitlab/real_mr.json")))
        with fakes.installed(cli):
            REAL.comment(1, "x\ny")
        self.assertEqual(json.loads(cli.raw_inputs[0]), {"body": "x\ny"})


class PartialTests(Quiet):
    def test_graphql_view_is_not_partial(self) -> None:
        with fakes.installed(github_cli()):
            self.assertIs(github().view(42)["partial"], False)

    def test_rest_fallback_is_partial(self) -> None:
        cli = github_cli()
        cli.handlers.insert(0, (api("graphql"), reply(stderr="gh: API rate limit exceeded (HTTP 403)", code=1)))
        with fakes.installed(cli):
            self.assertIs(github().view(42)["partial"], True)

    def test_gitlab_view_is_not_partial(self) -> None:
        with fakes.installed(gitlab_cli()):
            self.assertIs(gitlab().view(42)["partial"], False)


class BehindByTests(Quiet):
    def view(self, cli: Cli, *args: str) -> dict:
        out = io.StringIO()
        with fakes.installed(cli), contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(forge.main(["view", "42", *args]), 0)
        return json.loads(out.getvalue())

    def test_github_view_reports_the_count(self) -> None:
        cli = github_cli()
        data = self.view(cli, "--repo", "acme/widgets", "--forge", "github")
        self.assertEqual(data["behind_by"], 3)
        self.assertEqual(cli.count("gh", "api", f"repos/acme/widgets/compare/{BASE_SHA}...{SHA}"), 1)

    def test_gitlab_view_reports_the_count(self) -> None:
        cli = gitlab_cli()
        data = self.view(cli, "--repo", "acme/widgets", "--forge", "gitlab")
        self.assertEqual(data["behind_by"], 3)
        self.assertEqual(sum("repository/compare" in c[2] for c in cli.calls), 1)

    def test_real_gitlab_view_reports_the_count(self) -> None:
        out = io.StringIO()
        with fakes.installed(real_gitlab_cli()), contextlib.redirect_stdout(out):
            code = forge.main(["view", "1", "--repo", "gitlab.example.com/alice/tstack-sandbox", "--forge", "gitlab"])
        data = json.loads(out.getvalue())
        self.assertEqual((code, data["behind_by"], data["partial"]), (0, 1, False))
        # detailed_merge_status is `checking` in this response, so the state is not BEHIND
        self.assertEqual((data["head"], data["merge_state"]), (REAL_HEAD, "UNKNOWN"))

    def test_unknown_when_the_compare_fails_or_the_pr_is_not_open(self) -> None:
        cli = github_cli()
        cli.handlers.insert(0, (api(f"repos/acme/widgets/compare/{BASE_SHA}...{SHA}"), reply(stderr="gh: Not Found (HTTP 404)", code=1)))
        self.assertIsNone(self.view(cli, "--repo", "acme/widgets", "--forge", "github")["behind_by"])
        self.assertIsNone(forge.behind_by(github(), {"state": "merged", "base_sha": BASE_SHA, "head": SHA}))
        self.assertIsNone(forge.behind_by(github(), {"state": "open", "base_sha": None, "head": SHA}))


class ExternalStatusTests(Quiet):
    def checks(self, job_status: str = "pending") -> dict:
        jobs = fixture_json("gitlab/real_jobs.json")
        jobs[0]["status"] = job_status
        statuses = fixture("gitlab/statuses.json")
        with fakes.installed(real_gitlab_cli(json.dumps(jobs), statuses)):
            return REAL.checks(1)

    def test_statuses_join_the_jobs(self) -> None:
        checks = self.checks()
        self.assertEqual(
            {n: c["bucket"] for n, c in checks.items()},
            {"test": "pending", "ext-check": "fail", "ext-deploy": "pending", "ext-lint": "cancel"},
        )
        self.assertEqual(checks["ext-check"]["link"], "https://ci.example.com/build/17")

    def test_a_job_and_a_status_with_one_name_count_once(self) -> None:
        # the fixture has a `success` status named `test`; the job (pending) wins
        self.assertEqual(self.checks("pending")["test"]["bucket"], "pending")

    def test_a_failed_status_beats_a_pending_job(self) -> None:
        self.assertEqual(forge.rollup(self.checks("pending")), "fail")

    def test_without_statuses_nothing_changes(self) -> None:
        with fakes.installed(real_gitlab_cli()):
            self.assertEqual({n: c["bucket"] for n, c in REAL.checks(1).items()}, {"test": "cancel"})

    def test_an_allowed_failure_status_passes(self) -> None:
        statuses = fixture_json("gitlab/statuses.json")
        statuses[1]["allow_failure"] = True
        with fakes.installed(real_gitlab_cli(statuses=json.dumps(statuses))):
            self.assertEqual(REAL.checks(1)["ext-check"]["bucket"], "pass")

    def test_statuses_of_an_older_pipeline_are_ignored(self) -> None:
        statuses = fixture_json("gitlab/statuses.json")
        old = dict(statuses[1], id=800, status="failed", pipeline_id=280)
        new = dict(statuses[1], id=905, status="success", pipeline_id=286)
        jobs = fixture_json("gitlab/real_jobs.json")
        jobs[0]["status"] = "success"
        with fakes.installed(real_gitlab_cli(json.dumps(jobs), json.dumps([old, new]))):
            checks = REAL.checks(1)
        self.assertEqual(checks[statuses[1]["name"]]["bucket"], "pass")
        self.assertEqual(forge.rollup(checks), "pass")

    def test_the_newest_status_of_a_name_wins(self) -> None:
        statuses = fixture_json("gitlab/statuses.json")
        first = dict(statuses[1], id=800, status="failed", pipeline_id=286)
        second = dict(statuses[1], id=905, status="success", pipeline_id=286)
        jobs = fixture_json("gitlab/real_jobs.json")
        jobs[0]["status"] = "success"
        for rows in ([first, second], [second, first]):
            with fakes.installed(real_gitlab_cli(json.dumps(jobs), json.dumps(rows))):
                self.assertEqual(REAL.checks(1)[statuses[1]["name"]]["bucket"], "pass")


class BridgeTests(Quiet):
    """A bridge job (real_bridges.json: `child`, downstream pipeline 288 in project 294)."""

    def checks(self, jobs: str = "success", child_jobs: list | None = None, bridge: dict | None = None,
               child_reply: object = None) -> dict:
        own = fixture_json("gitlab/real_jobs.json")
        own[0]["status"] = jobs
        bridges = [bridge or fixture_json("gitlab/real_bridges.json")[0]]
        # Like the real API, the commit's statuses list each bridge job too.
        listed = [{"id": 903, "name": b["name"], "status": b["status"], "pipeline_id": 286,
                   "allow_failure": b.get("allow_failure", False), "target_url": b.get("web_url")} for b in bridges]
        cli = real_gitlab_cli(json.dumps(own), json.dumps(listed))
        cli.handlers.insert(0, (glab("projects/294/pipelines/286/bridges?per_page=100"), reply(json.dumps(bridges))))
        cli.handlers.insert(0, (
            glab("projects/294/pipelines/288/jobs?per_page=100"),
            child_reply or reply(json.dumps(child_jobs if child_jobs is not None else [])),
        ))
        with fakes.installed(cli):
            self.cli = cli
            return REAL.checks(1)

    def child_job(self, name: str, status: str, **extra: object) -> dict:
        return {"id": 900, "name": name, "status": status, "allow_failure": False,
                "web_url": "https://gitlab.example.com/alice/tstack-sandbox/-/jobs/900", **extra}

    def test_a_failed_child_job_is_a_named_check(self) -> None:
        checks = self.checks(child_jobs=[self.child_job("unit", "failed"), self.child_job("lint", "success")])
        self.assertEqual(
            {n: c["bucket"] for n, c in checks.items()},
            {"test": "pass", "child / unit": "fail", "child / lint": "pass"},
        )
        self.assertEqual(forge.rollup(checks), "fail")

    def test_a_green_job_with_a_pending_child_is_pending(self) -> None:
        checks = self.checks(child_jobs=[self.child_job("unit", "running")])
        self.assertEqual(forge.rollup(checks), "pending")

    def test_a_downstream_pipeline_without_jobs_is_the_bridge_check(self) -> None:
        checks = self.checks(child_jobs=[])
        self.assertEqual(checks["child"]["bucket"], "pending")
        self.assertEqual(checks["child"]["link"], "https://gitlab.example.com/alice/tstack-sandbox/-/pipelines/288")
        self.assertEqual(forge.rollup(checks), "pending")

    def test_a_bridge_without_a_downstream_pipeline_is_pending(self) -> None:
        bridge = dict(fixture_json("gitlab/real_bridges.json")[0], downstream_pipeline=None)
        for status in ("created", "pending", "running", "success"):
            with self.subTest(status=status):
                checks = self.checks(bridge=dict(bridge, status=status))
                self.assertEqual(checks["child"]["bucket"], "pending")
        self.assertEqual(self.checks(bridge=dict(bridge, status="failed"))["child"]["bucket"], "fail")

    def test_an_allowed_failure_in_the_child_passes(self) -> None:
        checks = self.checks(child_jobs=[self.child_job("unit", "failed", allow_failure=True)])
        self.assertEqual(checks["child / unit"]["bucket"], "pass")

    def test_an_allowed_failure_bridge_passes_its_failed_child_jobs(self) -> None:
        bridge = dict(fixture_json("gitlab/real_bridges.json")[0], allow_failure=True)
        checks = self.checks(child_jobs=[self.child_job("unit", "failed")], bridge=bridge)
        self.assertEqual(checks["child / unit"]["bucket"], "pass")
        self.assertEqual(forge.rollup(checks), "pass")

    def test_the_bridge_listed_as_a_status_is_not_a_second_row(self) -> None:
        bridge = dict(fixture_json("gitlab/real_bridges.json")[0], status="canceled")
        checks = self.checks(child_jobs=[self.child_job("unit", "success")], bridge=bridge)
        self.assertEqual(sorted(checks), ["child / unit", "test"])
        self.assertEqual(forge.rollup(checks), "pass")

    def test_a_failed_grandchild_pipeline_is_the_bridge_row(self) -> None:
        bridge = fixture_json("gitlab/real_bridges.json")[0]
        bridge["downstream_pipeline"]["status"] = "failed"
        checks = self.checks(child_jobs=[self.child_job("trigger", "success")], bridge=bridge)
        self.assertEqual({n: c["bucket"] for n, c in checks.items()},
                         {"test": "pass", "child / trigger": "pass", "child": "fail"})
        bridge["downstream_pipeline"]["status"] = "canceled"
        self.assertEqual(self.checks(child_jobs=[self.child_job("trigger", "success")], bridge=bridge)["child"]["bucket"], "cancel")
        bridge["allow_failure"] = True
        bridge["downstream_pipeline"]["status"] = "failed"
        checks = self.checks(child_jobs=[self.child_job("trigger", "success")], bridge=bridge)
        self.assertEqual(forge.rollup(checks), "pass")

    def test_a_failed_child_job_needs_no_bridge_row(self) -> None:
        bridge = fixture_json("gitlab/real_bridges.json")[0]
        bridge["downstream_pipeline"]["status"] = "failed"
        checks = self.checks(child_jobs=[self.child_job("unit", "failed")], bridge=bridge)
        self.assertEqual(sorted(checks), ["child / unit", "test"])

    def test_a_manual_bridge_reads_skipping(self) -> None:
        bridge = dict(fixture_json("gitlab/real_bridges.json")[0], downstream_pipeline=None, status="manual")
        checks = self.checks(bridge=bridge)
        self.assertEqual(checks["child"]["bucket"], "skipping")
        self.assertEqual(forge.rollup(checks), "pass")

    def test_an_unreadable_downstream_project_falls_back_to_the_pipeline_status(self) -> None:
        checks = self.checks(child_reply=reply(stderr="glab: 404 Not Found (HTTP 404)", code=1))
        self.assertEqual(checks["child"]["bucket"], "pending")

    def test_a_transient_error_reading_the_child_is_raised(self) -> None:
        with self.assertRaises(forge.ForgeError):
            self.checks(child_reply=reply(stderr="glab: HTTP 503", code=1))

    def test_calls_are_bounded(self) -> None:
        self.checks(child_jobs=[self.child_job("unit", "success")])
        paths = [a[2] for a in (c for c in self.cli.calls) if a[:2] == ["glab", "api"]]
        self.assertEqual(sum("/bridges" in p for p in paths), 1)
        self.assertEqual(sum("/jobs" in p for p in paths), 2)


class ApprovalTests(Quiet):
    def view(self, approvals: str | None = None, **handler: object) -> tuple[dict, Cli]:
        cli = real_gitlab_cli()
        if approvals is not None or handler:
            cli.handlers.insert(0, (glab(f"{PROJECT}/merge_requests/1/approvals"), handler.get("answer") or reply(approvals)))
        with fakes.installed(cli):
            return REAL.view(1), cli

    def test_no_approvals_is_no_reviews(self) -> None:
        cr, _ = self.view()
        self.assertEqual(cr["reviews"], [])

    def test_approvals_become_approved_reviews(self) -> None:
        body = fixture_json("gitlab/real_approvals.json")
        body["approved_by"] = [{"user": {"id": 25, "username": "alice", "name": "Alice Example", "bot": False}}]
        cr, _ = self.view(json.dumps(body))
        (review,) = cr["reviews"]
        self.assertEqual((review["author"], review["state"], review["body"], review["bot"]), ("alice", "approved", "", False))
        self.assertIsNone(review["commit"])  # no approved_at: the commit is unknown
        self.assertEqual(review["url"], cr["url"])
        self.assertEqual(set(review), {"id", "url", "body", "author", "bot", "created", "state", "commit"})

    def approved_at(self, at: str, pushed: str | None = "2026-12-02T19:41:17.000-08:00", sha: str = REAL_HEAD) -> dict:
        body = {"approved_by": [{"user": {"id": 25, "username": "alice"}, "approved_at": at}]}
        cli = real_gitlab_cli()
        cli.handlers.insert(0, (glab(f"{PROJECT}/merge_requests/1/approvals"), reply(json.dumps(body))))
        versions = [  # newest first, as GitLab lists them; the head was pushed twice
            {"id": 3, "head_commit_sha": sha, "created_at": "2026-12-04T00:00:00.000Z"},
            {"id": 2, "head_commit_sha": sha, "created_at": pushed},
            {"id": 1, "head_commit_sha": "0" * 40, "created_at": "2026-11-30T00:00:00.000Z"},
        ]
        answer = reply(json.dumps(versions)) if pushed else reply(stderr="glab: 404 Not Found (HTTP 404)", code=1)
        cli.handlers.insert(0, (glab(f"{PROJECT}/merge_requests/1/versions?per_page=100"), answer))
        with fakes.installed(cli):
            cr = REAL.view(1)
        return cr["reviews"][0] | {"head": cr["head"]}

    def test_an_approval_after_the_head_commit_is_on_the_head(self) -> None:
        review = self.approved_at("2026-12-03T05:00:00.000Z")
        self.assertEqual(review["commit"], review["head"])
        self.assertIn("2026-12-03T05:00:00.000Z", review["id"])

    def test_an_approval_before_the_head_commit_is_not_on_the_head(self) -> None:
        self.assertIsNone(self.approved_at("2026-12-01T00:00:00.000Z")["commit"])

    def test_a_reapproval_is_a_new_id(self) -> None:
        first = self.approved_at("2026-12-01T00:00:00.000Z")
        self.assertNotEqual(first["id"], self.approved_at("2026-12-03T05:00:00.000Z")["id"])

    def test_an_approval_before_the_head_was_pushed_is_not_on_the_head(self) -> None:
        # After the commit could have been made, but before the push (03:41Z).
        self.assertIsNone(self.approved_at("2026-12-03T03:00:00.000Z")["commit"])

    def test_unreadable_versions_leave_the_commit_unknown(self) -> None:
        self.assertIsNone(self.approved_at("2026-12-03T05:00:00.000Z", pushed=None)["commit"])

    def test_no_version_with_the_head_leaves_the_commit_unknown(self) -> None:
        self.assertIsNone(self.approved_at("2026-12-03T05:00:00.000Z", sha="f" * 40)["commit"])

    def test_an_approval_does_not_move_the_cursor_or_count_as_a_comment(self) -> None:
        plain, _ = self.view()
        body = {"approved_by": [{"user": {"id": 25, "username": "alice"}}]}
        cr, _ = self.view(json.dumps(body))
        self.assertEqual(cr["cursor"], plain["cursor"])
        self.assertEqual(forge.new_comments(cr, None, skip=()), forge.new_comments(plain, None, skip=()))

    def test_view_makes_one_approvals_call(self) -> None:
        _, cli = self.view()
        self.assertEqual(sum(c[2].endswith("/merge_requests/1/approvals") for c in cli.calls if c[:2] == ["glab", "api"]), 1)

    def test_an_unavailable_endpoint_leaves_reviews_empty(self) -> None:
        cr, _ = self.view(answer=reply(stderr="glab: 403 Forbidden (HTTP 403)", code=1))
        self.assertEqual(cr["reviews"], [])

    def test_a_transient_error_is_raised(self) -> None:
        with self.assertRaises(forge.ForgeError):
            self.view(answer=reply(stderr="glab: HTTP 503", code=1))


class Http429Tests(unittest.TestCase):
    def proc(self, stderr: str, stdout: str = "") -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess([], 1, stdout, stderr)

    def test_the_forms_glab_prints(self) -> None:
        for stderr in ("glab: 429 Too Many Requests (HTTP 429)", "glab: HTTP 429", "HTTP 429"):
            with self.subTest(stderr=stderr):
                self.assertTrue(forge.is_429(self.proc(stderr)))
        self.assertTrue(forge.is_429(self.proc("", "HTTP/2.0 429 Too Many Requests\n\n")))

    def test_other_errors_and_paths_with_429_do_not_match(self) -> None:
        for stderr in (
            "glab: 404 Not found (HTTP 404)", "glab: 401 Unauthorized (HTTP 401)", "glab: HTTP 404",
            "glab: 404 Not Found for projects/429 (HTTP 404)", "glab: HTTP 4290", "glab: 404 Not Found: /merge_requests/429",
        ):
            with self.subTest(stderr=stderr):
                self.assertFalse(forge.is_429(self.proc(stderr)))


class RealGlabShapeTests(Quiet):
    def rate(self, text: str) -> dict:
        cli = Cli().on(glab("projects/acme%2Fwidgets", "--include"), reply(text))
        with fakes.installed(cli):
            return gitlab().rate()

    def test_rate_reads_the_real_header_layout(self) -> None:
        text = real_headers(fixture("gitlab/real_project_include.txt"))
        self.assertIn("OK\nCache-Control", text)
        self.assertIn("\r\n\r\n{", text)
        self.assertEqual(self.rate(text), {"forge": "gitlab", "host": "gitlab.example.com", "limited": False})

    def test_rate_reads_limit_headers_in_the_real_layout(self) -> None:
        text = real_headers(fixture("gitlab/project_headers.txt"))
        self.assertEqual(self.rate(text), self.rate(fixture("gitlab/project_headers.txt")))
        self.assertEqual(self.rate(text)["remaining"], 10)

    def test_a_429_in_the_real_layout(self) -> None:
        text = real_headers("HTTP/2.0 429 Too Many Requests\nRetry-After: 30\nRatelimit-Limit: 2000\n\n{}")
        cli = Cli().on(glab("projects/acme%2Fwidgets", "--include"), reply(text, stderr="glab: HTTP 429", code=1))
        with fakes.installed(cli):
            rate = gitlab().rate()
        self.assertEqual((rate["limited"], rate["remaining"], rate["retry_after"], rate["limit"]), (True, 0, 30, 2000))
        self.assertEqual(cli.count("glab"), 1)

    def test_paginate_output_ends_with_an_empty_page(self) -> None:
        text = fixture("gitlab/real_paginate_trailing_empty.txt")
        self.assertTrue(text.rstrip().endswith("][]"))
        self.assertEqual([len(page) for page in forge.json_stream(text)], [1, 1, 0])
        self.assertEqual([c["short_id"] for c in forge.json_values(text)], ["da4c93df", "18bb8e8a"])

    def test_an_empty_last_page_after_several_pages(self) -> None:
        jobs = fixture_json("gitlab/real_jobs.json")
        text = json.dumps(jobs) + json.dumps(jobs) + "[]\n"
        self.assertEqual(len(forge.json_values(text)), 2 * len(jobs))
        cli = Cli().on(glab("projects/294/pipelines/286/jobs?per_page=100"), reply(text))
        with fakes.installed(cli):
            self.assertEqual(len(REAL.get("projects/294/pipelines/286/jobs", paginate=True)), 2 * len(jobs))

    def test_every_page_empty_is_an_empty_list(self) -> None:
        self.assertEqual(forge.json_values("[][]"), [])

    def test_real_error_lines_are_the_message(self) -> None:
        for line in ("glab: 404 Not found (HTTP 404)", "glab: 401 Unauthorized (HTTP 401)", "glab: HTTP 404"):
            with self.subTest(line=line):
                cli = Cli().on(("glab",), reply(stdout='{"message":"x"}', stderr=line + "\n", code=1))
                with fakes.installed(cli), self.assertRaises(forge.ForgeError) as caught:
                    gitlab().get("user")
                self.assertEqual(str(caught.exception), line)
                self.assertFalse(caught.exception.transient)
                self.assertEqual(cli.count("glab"), 1)

    def test_a_bare_429_is_retried_as_transient(self) -> None:
        answers = [reply(stderr="glab: HTTP 429", code=1), reply("{}")]
        cli = Cli().on(("glab",), lambda _a, _i: answers.pop(0))
        with fakes.installed(cli):
            self.assertEqual(gitlab().get("user"), {})
        self.assertEqual(cli.count("glab"), 2)

    def test_the_real_merge_request_and_discussions_normalize(self) -> None:
        with fakes.installed(real_gitlab_cli()):
            cr = REAL.view(1)
        self.assertEqual((cr["author"], cr["viewer"], cr["state"], cr["base"]), ("alice", "alice", "open", "main"))
        self.assertEqual((cr["head"], cr["base_sha"], cr["is_cross_repo"]), (REAL_HEAD, REAL_BASE, False))
        self.assertEqual(len(cr["threads"]), 1)
        self.assertEqual(len(cr["threads"][0]["comments"]), 2)
        self.assertEqual(len(cr["comments"]), 3)


if __name__ == "__main__":
    unittest.main()
