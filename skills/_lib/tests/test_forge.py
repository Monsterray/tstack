"""Tests for forge.py. gh, glab and git output comes from fixtures; nothing touches the network."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import config as forge_config  # noqa: E402
import fakes  # noqa: E402
import forge  # noqa: E402
from fakes import Cli, fixture, fixture_json, reply  # noqa: E402

SHA = "9f3c2a71b0d84e5f6a7b8c9d0e1f2a3b4c5d6e7f"
BASE_SHA = "5b6c7d8e9f0a1b2c3d4e5f60718293a4b5c6d7e8"


def api(*path: str):
    return ("gh", "api", *path)


def glab(*path: str):
    return ("glab", "api", *path)


def github_cli() -> Cli:
    cli = Cli()
    cli.on(api("graphql"), reply(fixture("github/graphql_pr.json")))
    cli.on(("gh", "pr", "checks"), reply(fixture("github/pr_checks.json"), code=8))
    cli.on(("gh", "pr", "view"), reply('{"number": 42}'))
    cli.on(("gh", "pr", "diff"), reply("src/cache.py\ntests/test_cache.py\n"))
    cli.on(api("repos/acme/widgets/compare/" + SHA + "..." + BASE_SHA), reply(fixture("github/compare.json")))
    cli.on(api("repos/acme/widgets/compare/" + BASE_SHA + "..." + SHA), reply(fixture("github/compare.json")))
    cli.on(api("rate_limit"), reply(fixture("github/rate_limit.json")))
    cli.on(api("repos/acme/widgets/rules/branches/main"), reply(fixture("github/rules_branch.json")))
    cli.on(api("repos/acme/widgets/branches/main/protection/required_status_checks"), reply(fixture("github/protection_checks.json")))
    cli.on(api("repos/acme/widgets/pulls/42"), reply(fixture("github/pull_rest.json")))
    cli.on(api("user"), reply(fixture("github/user.json")))
    cli.on(api("repos/acme/widgets/commits/" + SHA + "/check-runs"), reply(fixture("github/check_runs.json")))
    return cli


MR = "projects/acme%2Fwidgets/merge_requests/42"


def gitlab_cli() -> Cli:
    cli = Cli()
    cli.on(glab(MR + "/discussions?per_page=100"), reply(fixture("gitlab/discussions_page1.json") + "\n" + fixture("gitlab/discussions_page2.json")))
    cli.on(glab(MR + "/pipelines"), reply(fixture("gitlab/pipelines.json")))
    cli.on(glab(MR + "/approvals"), reply('{"approved_by": []}'))
    cli.on(glab(MR + "/diffs?per_page=100"), reply(fixture("gitlab/diffs.json")))
    cli.on(glab(MR, "-X", "PUT"), reply("{}"))
    cli.on(glab(MR + "/notes", "-X", "POST"), reply(fixture("gitlab/note.json")))
    cli.on(glab(MR), reply(fixture("gitlab/mr.json")))
    cli.on(glab("projects/acme%2Fwidgets/repository/branches/main"), reply(fixture("gitlab/branch.json")))
    cli.on(glab("projects/77/pipelines/3002/jobs?per_page=100"), reply(fixture("gitlab/jobs_page1.json") + fixture("gitlab/jobs_page2.json")))
    cli.on(glab("projects/77/pipelines/3002/bridges?per_page=100"), reply("[]"))
    cli.on(lambda argv: argv[:3] == ["glab", "api", "projects/acme%2Fwidgets/repository/compare?from=" + argv[2].split("from=")[-1]] and "repository/compare" in argv[2], reply(fixture("gitlab/compare.json")))
    cli.on(lambda argv: "/repository/commits/" in argv[2] and "/statuses" in argv[2], reply("[]"))
    cli.on(glab("projects/acme%2Fwidgets/merge_requests", "-X", "POST"), reply(fixture("gitlab/mr_created.json")))
    cli.on(glab("projects/acme%2Fwidgets", "--include"), reply(fixture("gitlab/project_headers.txt")))
    cli.on(glab("projects/acme%2Fwidgets"), reply(fixture("gitlab/project.json")))
    cli.on(glab("projects/78"), reply(fixture("gitlab/project_fork.json")))
    cli.on(glab("user"), reply(fixture("gitlab/user.json")))
    return cli


def github() -> forge.GitHub:
    return forge.GitHub(forge.Repo("github", "github.com", "acme/widgets"))


def gitlab() -> forge.GitLab:
    return forge.GitLab(forge.Repo("gitlab", "gitlab.example.com", "acme/widgets"))


class Quiet(unittest.TestCase):
    def setUp(self) -> None:
        patch = mock.patch.object(forge.time, "sleep", lambda _s: None)
        patch.start()
        self.addCleanup(patch.stop)
        quiet = mock.patch.object(forge, "log", lambda _m: None)
        quiet.start()
        self.addCleanup(quiet.stop)


class RemoteTests(unittest.TestCase):
    def test_split_remote_forms(self) -> None:
        cases = {
            "https://github.com/acme/widgets": ("github.com", "acme/widgets"),
            "https://github.com/acme/widgets.git": ("github.com", "acme/widgets"),
            "https://github.com/acme/widgets/": ("github.com", "acme/widgets"),
            "git@github.com:acme/widgets.git": ("github.com", "acme/widgets"),
            "ssh://git@gitlab.example.com:2222/acme/team/widgets.git": ("gitlab.example.com", "acme/team/widgets"),
            "ssh://git@gitlab.example.com/acme/widgets.git": ("gitlab.example.com", "acme/widgets"),
            "https://gitlab.example.com:8443/acme/widgets.git": ("gitlab.example.com:8443", "acme/widgets"),
            "https://user:token@GitLab.Example.com/acme/widgets": ("gitlab.example.com", "acme/widgets"),
            "gitlab.example.com:acme/widgets.git": ("gitlab.example.com", "acme/widgets"),
        }
        for url, expected in cases.items():
            with self.subTest(url=url):
                self.assertEqual(forge.split_remote(url), expected)

    def test_split_remote_rejects_bad_urls(self) -> None:
        for url in ("", "https://github.com/acme", "/srv/git/widgets.git"):
            with self.subTest(url=url), self.assertRaises(forge.UsageError):
                forge.split_remote(url)

    def test_forge_of_known_names(self) -> None:
        for host, kind in (
            ("github.com", "github"), ("github.example.org", "github"), ("acme.ghe.com", "github"),
            ("gitlab.com", "gitlab"), ("gitlab.example.com:8443", "gitlab"),
        ):
            with self.subTest(host=host):
                self.assertEqual(forge.forge_of(host), kind)
        self.assertEqual(forge.forge_of("git.example.com", "gitlab"), "gitlab")

    def test_forge_of_probes_unknown_hosts(self) -> None:
        cli = Cli().on(("gh", "auth", "status"), reply(code=1)).on(("glab", "auth", "status"), reply())
        with fakes.installed(cli):
            self.assertEqual(forge.forge_of("git.example.com"), "gitlab")
        self.assertEqual(cli.calls[0][:3], ["gh", "auth", "status"])

    def test_forge_of_unknown_host_is_an_error(self) -> None:
        cli = Cli().on(("gh", "auth", "status"), reply(code=1)).on(("glab", "auth", "status"), reply(code=1))
        with fakes.installed(cli), self.assertRaises(forge.UsageError) as caught:
            forge.forge_of("git.example.com")
        self.assertIn("--forge", str(caught.exception))

    def test_forge_of_skips_a_missing_cli(self) -> None:
        def run(argv, **_kw):
            if argv[0] == "gh":
                raise FileNotFoundError
            return reply()
        with mock.patch("subprocess.run", run):
            self.assertEqual(forge.forge_of("git.example.com"), "gitlab")

    def test_parse_url(self) -> None:
        self.assertEqual(
            forge.parse_url("https://github.com/acme/widgets/pull/42/files"),
            (forge.Repo("github", "github.com", "acme/widgets"), 42),
        )
        self.assertEqual(
            forge.parse_url("https://gitlab.example.com/acme/team/widgets/-/merge_requests/7"),
            (forge.Repo("gitlab", "gitlab.example.com", "acme/team/widgets"), 7),
        )
        self.assertEqual(
            forge.parse_url("https://gitlab.example.com/acme/widgets/merge_requests/7?x=1"),
            (forge.Repo("gitlab", "gitlab.example.com", "acme/widgets"), 7),
        )
        for raw in ("42", "https://github.com/acme/widgets", "nonsense"):
            self.assertIsNone(forge.parse_url(raw))

    def test_roots_strip_the_gitlab_path_prefix(self) -> None:
        roots = ["example.com:8443/apps/gitlab", "example.com/gitlab"]
        self.assertEqual(
            forge.parse_url("https://example.com/gitlab/acme/team/widgets/-/merge_requests/7", roots),
            (forge.Repo("gitlab", "example.com", "acme/team/widgets"), 7),
        )
        self.assertEqual(
            forge.parse_url("https://example.com:8443/apps/gitlab/acme/widgets/-/merge_requests/7?x=1", roots),
            (forge.Repo("gitlab", "example.com:8443", "acme/widgets"), 7),
        )
        # A group that merely starts like the root, another host, no roots: unchanged.
        for raw, roots_, slug in (
            ("https://example.com/gitlab-team/widgets/-/merge_requests/7", roots, "gitlab-team/widgets"),
            ("https://example.com/other/gitlab/widgets/-/merge_requests/7", roots, "other/gitlab/widgets"),
            ("https://gitlab.example.com/gitlab/widgets/-/merge_requests/7", roots, "gitlab/widgets"),
            ("https://example.com/gitlab/widgets/-/merge_requests/7", [], "gitlab/widgets"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(forge.parse_url(raw, roots_)[0].slug, slug)

    def test_roots_strip_the_gitlab_path_prefix_of_http_remotes(self) -> None:
        roots = ["example.com/gitlab"]
        cases = {
            "https://example.com/gitlab/acme/widgets.git": ("example.com", "acme/widgets"),
            "https://user:token@Example.com/gitlab/acme/team/widgets": ("example.com", "acme/team/widgets"),
            "https://example.com/acme/widgets.git": ("example.com", "acme/widgets"),
            "ssh://git@example.com/gitlab/widgets.git": ("example.com", "gitlab/widgets"),  # ssh has no root
            "git@example.com:gitlab/widgets.git": ("example.com", "gitlab/widgets"),
        }
        for url, expected in cases.items():
            with self.subTest(url=url):
                self.assertEqual(forge.split_remote(url, roots), expected)
        self.assertEqual(forge.split_remote("https://example.com/gitlab/acme/widgets.git"), ("example.com", "gitlab/acme/widgets"))

    def test_gitlab_roots_from_env_and_config(self) -> None:
        with tempfile.TemporaryDirectory() as root, mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": root, "APPDATA": root}):
            make_checkout(root)
            self.assertEqual(forge.gitlab_roots(root, {}), [])
            self.assertEqual(
                forge.gitlab_roots(root, {"GITLAB_HOST": "https://Example.com/gitlab/"}), ["example.com/gitlab"]
            )
            self.assertEqual(forge.gitlab_roots(root, {"GITLAB_HOST": "gitlab.example.com"}), ["gitlab.example.com"])
            if forge_config.tomllib is not None:
                os.makedirs(os.path.join(root, "tstack"))
                with open(os.path.join(root, "tstack", "config.toml"), "w", encoding="utf-8") as handle:
                    handle.write('[gitlab]\nroots = ["example.org/apps/gitlab", "example.com/gitlab"]\n')
                self.assertEqual(
                    forge.gitlab_roots(root, {"GITLAB_HOST": "example.com/gitlab"}),
                    ["example.org/apps/gitlab", "example.com/gitlab"],
                )


class DetectTests(unittest.TestCase):
    def make_repo(self, root: str, url: str) -> str:
        def git(*args: str) -> None:
            subprocess.run(["git", "-C", root, *args], check=True, capture_output=True)
        git("init", "-q", "-b", "work")
        git("remote", "add", "origin", url)
        return root

    def test_detect_uses_the_origin_remote(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            self.make_repo(root, "git@gitlab.example.com:acme/team/widgets.git")
            self.assertEqual(forge.detect(root), forge.Repo("gitlab", "gitlab.example.com", "acme/team/widgets"))

    def test_detect_prefers_the_push_url(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            self.make_repo(root, "https://github.com/upstream/widgets.git")
            subprocess.run(["git", "-C", root, "remote", "set-url", "--push", "origin", "git@github.com:acme/widgets.git"], check=True)
            self.assertEqual(forge.detect(root).slug, "acme/widgets")

    def test_detect_follows_push_remote_settings(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            self.make_repo(root, "https://github.com/upstream/widgets.git")
            subprocess.run(["git", "-C", root, "remote", "add", "fork", "https://github.com/acme/widgets.git"], check=True)
            subprocess.run(["git", "-C", root, "config", "remote.pushDefault", "fork"], check=True)
            self.assertEqual(forge.detect(root).slug, "acme/widgets")
            subprocess.run(["git", "-C", root, "remote", "add", "other", "https://github.com/acme/other.git"], check=True)
            subprocess.run(["git", "-C", root, "config", "branch.work.pushRemote", "other"], check=True)
            self.assertEqual(forge.detect(root).slug, "acme/other")

    def test_detect_without_a_remote(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            subprocess.run(["git", "-C", root, "init", "-q"], check=True)
            with self.assertRaises(forge.UsageError):
                forge.detect(root)

    def test_forced_forge_skips_the_probe(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            self.make_repo(root, "https://git.example.com/acme/widgets.git")
            self.assertEqual(forge.detect(root, "gitlab").forge, "gitlab")


REAL_RUN = subprocess.run


def checkout_cli() -> Cli:
    """git runs for real. `gh repo view` is emulated from the checkout it runs in:
    the remote marked `gh-resolved = base`, else the only remote."""
    cli = Cli()

    def view(_argv: list[str], _input: str | None) -> subprocess.CompletedProcess[str]:
        root = cli.cwds[-1]
        def git(*args: str) -> str:
            return REAL_RUN(["git", "-C", str(root), *args], capture_output=True, text=True).stdout.strip()
        resolved = git("config", "--get-regexp", r"remote\..*\.gh-resolved").split()
        remotes = git("remote").split()
        name = resolved[0].split(".")[1] if resolved[1:] == ["base"] else remotes[0] if len(remotes) == 1 else None
        if name is None:
            return reply(stderr="multiple remotes, run gh repo set-default", code=1)
        host, slug = forge.split_remote(git("remote", "get-url", name))
        return reply(json.dumps({"nameWithOwner": slug, "url": f"https://{host}/{slug}"}))

    cli.on(lambda argv: argv[0] == "git", lambda argv, _i: REAL_RUN(argv, capture_output=True, text=True))
    cli.on(("gh", "repo", "view"), view)
    return cli


def make_checkout(root: str, **remotes: str) -> str:
    subprocess.run(["git", "-C", root, "init", "-q", "-b", "work"], check=True)
    for name, url in remotes.items():
        subprocess.run(["git", "-C", root, "remote", "add", name, url], check=True)
    return root


class CleanEnv(unittest.TestCase):
    """Tests that must not see the developer's GH_REPO or GH_HOST."""

    def setUp(self) -> None:
        patch = mock.patch.dict(os.environ)
        patch.start()
        self.addCleanup(patch.stop)
        os.environ.pop("GH_REPO", None)
        os.environ.pop("GH_HOST", None)
        os.environ.pop("GITLAB_HOST", None)


class LocateTests(CleanEnv):
    def test_an_mr_url_under_a_gitlab_root(self) -> None:
        with tempfile.TemporaryDirectory() as empty, mock.patch.dict(os.environ, {"GITLAB_HOST": "example.com/gitlab"}):
            client, number = forge.locate("https://example.com/gitlab/g/sub/p/-/merge_requests/3", path=empty)
        self.assertEqual((client.host, client.slug, number), ("example.com", "g/sub/p", 3))

    def test_number_uses_the_checkout(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            make_checkout(root, origin="https://github.com/acme/widgets.git")
            with fakes.installed(checkout_cli()):
                client, number = forge.locate("#42", path=root)
        self.assertIsInstance(client, forge.GitHub)
        self.assertEqual((client.slug, number), ("acme/widgets", 42))

    def test_gitlab_bang_number(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            subprocess.run(["git", "-C", root, "init", "-q"], check=True)
            subprocess.run(["git", "-C", root, "remote", "add", "origin", "git@gitlab.example.com:acme/widgets.git"], check=True)
            client, number = forge.locate("!7", path=root)
        self.assertIsInstance(client, forge.GitLab)
        self.assertEqual((client.host, number), ("gitlab.example.com", 7))

    def test_url_needs_no_checkout(self) -> None:
        with tempfile.TemporaryDirectory() as empty:
            client, number = forge.locate("https://gitlab.example.com/acme/widgets/-/merge_requests/7", path=empty)
        self.assertIsInstance(client, forge.GitLab)
        self.assertEqual((client.slug, number), ("acme/widgets", 7))

    def test_repo_without_a_checkout_means_github(self) -> None:
        with tempfile.TemporaryDirectory() as empty:
            client, number = forge.locate("5", repo="acme/widgets", path=empty)
        self.assertIsInstance(client, forge.GitHub)
        self.assertEqual((client.host, client.slug, number), ("github.com", "acme/widgets", 5))

    def test_repo_with_host_prefix(self) -> None:
        with tempfile.TemporaryDirectory() as empty:
            client, _ = forge.locate("5", repo="gitlab.example.com/acme/team/widgets", path=empty)
        self.assertIsInstance(client, forge.GitLab)
        self.assertEqual((client.host, client.slug), ("gitlab.example.com", "acme/team/widgets"))

    def test_repo_overrides_the_url_slug(self) -> None:
        with tempfile.TemporaryDirectory() as empty:
            client, _ = forge.locate("https://github.com/acme/widgets/pull/1", repo="acme/other", path=empty)
        self.assertEqual(client.slug, "acme/other")

    def test_bad_input(self) -> None:
        with tempfile.TemporaryDirectory() as empty:
            for raw, repo in (("abc", None), ("0", "acme/widgets"), ("5", "widgets"), ("5", None)):
                with self.subTest(raw=raw, repo=repo), self.assertRaises(forge.UsageError):
                    forge.locate(raw, repo=repo, path=empty)


class RepoOfTests(CleanEnv):
    FORK = "https://github.com/me/widgets.git"
    PARENT = "https://github.com/acme/widgets.git"

    def fork_checkout(self, root: str, resolved: bool = True) -> str:
        make_checkout(root, origin=self.FORK, upstream=self.PARENT)
        if resolved:
            subprocess.run(["git", "-C", root, "config", "remote.upstream.gh-resolved", "base"], check=True)
        return root

    def test_a_fork_checkout_resolves_to_the_parent(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            self.fork_checkout(root)
            cli = checkout_cli()
            with fakes.installed(cli):
                client, number = forge.locate("30", path=root)
                repo = forge.repo_of(None, path=root)
        self.assertEqual((client.host, client.slug, number), ("github.com", "acme/widgets", 30))
        self.assertEqual(repo, forge.Repo("github", "github.com", "acme/widgets"))
        self.assertEqual(str(cli.cwds[-1]), root)  # gh runs in the checkout

    def test_the_push_remote_is_not_used_for_github(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            self.fork_checkout(root)
            subprocess.run(["git", "-C", root, "config", "remote.pushDefault", "origin"], check=True)
            self.assertEqual(forge.detect(root).slug, "me/widgets")
            with fakes.installed(checkout_cli()):
                self.assertEqual(forge.repo_of(None, path=root).slug, "acme/widgets")

    def test_gh_failure_is_a_usage_error_not_a_guess(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            self.fork_checkout(root, resolved=False)
            with fakes.installed(checkout_cli()), self.assertRaises(forge.UsageError) as caught:
                forge.repo_of(None, path=root)
        self.assertIn("gh repo set-default", str(caught.exception))

    def test_gh_repo_env_overrides_without_calling_gh(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            self.fork_checkout(root)
            cli = checkout_cli()
            with fakes.installed(cli), mock.patch.dict(os.environ, {"GH_REPO": "other/thing"}):
                self.assertEqual(forge.repo_of(None, path=root), forge.Repo("github", "github.com", "other/thing"))
            self.assertEqual(cli.count("gh"), 0)
            with fakes.installed(cli), mock.patch.dict(os.environ, {"GH_REPO": "ghe.example.com/other/thing"}):
                self.assertEqual(forge.repo_of(None, path=root), forge.Repo("github", "ghe.example.com", "other/thing"))
            with fakes.installed(cli), mock.patch.dict(os.environ, {"GH_REPO": "other/thing", "GH_HOST": "ghe.example.com"}):
                self.assertEqual(forge.repo_of(None, path=root).host, "ghe.example.com")

    def test_gh_repo_env_works_without_a_checkout(self) -> None:
        with tempfile.TemporaryDirectory() as empty, mock.patch.dict(os.environ, {"GH_REPO": "other/thing"}):
            self.assertEqual(forge.repo_of(None, path=empty).slug, "other/thing")

    def test_a_missing_gh_falls_back_to_the_push_remote(self) -> None:
        def run(argv, **kw):
            if argv[0] == "gh":
                raise FileNotFoundError
            return REAL_RUN(argv, **kw)
        with tempfile.TemporaryDirectory() as root:
            self.fork_checkout(root)
            with mock.patch("subprocess.run", run):
                self.assertEqual(forge.repo_of(None, path=root).slug, "me/widgets")

    def test_no_checkout_and_no_repo(self) -> None:
        with tempfile.TemporaryDirectory() as empty, self.assertRaises(forge.UsageError):
            forge.repo_of(None, path=empty)

    def test_a_bare_repo_means_github_com_whatever_the_checkout(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            make_checkout(root, origin="https://github.example.org/acme/widgets.git")
            self.assertEqual(forge.repo_of("acme/widgets", path=root), forge.Repo("github", "github.com", "acme/widgets"))

    def test_forced_gitlab_in_a_github_checkout_means_gitlab_com(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            make_checkout(root, origin="https://github.com/acme/widgets.git")
            self.assertEqual(
                forge.repo_of("g/p", forced="gitlab", path=root), forge.Repo("gitlab", "gitlab.com", "g/p")
            )

    def test_a_bare_repo_follows_gh_host(self) -> None:
        with tempfile.TemporaryDirectory() as root, mock.patch.dict(os.environ, {"GH_HOST": "GHE.example.com"}):
            make_checkout(root, origin="https://github.com/acme/widgets.git")
            client, _ = forge.locate("5", repo="acme/widgets", path=root)
        self.assertEqual((client.host, client.slug), ("ghe.example.com", "acme/widgets"))
        self.assertEqual(client.target, "ghe.example.com/acme/widgets")

    def test_host_prefix_beats_gh_host(self) -> None:
        with tempfile.TemporaryDirectory() as empty, mock.patch.dict(os.environ, {"GH_HOST": "ghe.example.com"}):
            self.assertEqual(
                forge.repo_of("github.example.org/acme/widgets", path=empty),
                forge.Repo("github", "github.example.org", "acme/widgets"),
            )

    def test_a_bare_repo_in_a_gitlab_checkout_keeps_the_gitlab_host(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            make_checkout(root, origin="git@gitlab.example.com:me/widgets.git")
            self.assertEqual(forge.repo_of("acme/widgets", path=root), forge.Repo("gitlab", "gitlab.example.com", "acme/widgets"))

    def test_forge_flag_forces_the_forge_for_a_bare_repo(self) -> None:
        with tempfile.TemporaryDirectory() as empty:
            self.assertEqual(forge.repo_of("acme/widgets", "gitlab", empty), forge.Repo("gitlab", "gitlab.com", "acme/widgets"))

    def test_gitlab_checkout_uses_the_push_remote_without_asking_gh(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            make_checkout(root, origin="git@gitlab.example.com:me/widgets.git", upstream="git@gitlab.example.com:acme/widgets.git")
            cli = checkout_cli()
            with fakes.installed(cli):
                self.assertEqual(forge.repo_of(None, path=root), forge.Repo("gitlab", "gitlab.example.com", "me/widgets"))
            self.assertEqual(cli.count("gh"), 0)

    def test_a_dotted_group_is_not_a_host(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            make_checkout(root, origin="git@gitlab.example.com:me/widgets.git")
            self.assertEqual(
                forge.repo_of("group.x/sub/proj", path=root), forge.Repo("gitlab", "gitlab.example.com", "group.x/sub/proj")
            )
        with tempfile.TemporaryDirectory() as empty, fakes.installed(Cli()):
            self.assertEqual(
                forge.repo_of("group.x/sub/proj", "gitlab", empty), forge.Repo("gitlab", "gitlab.com", "group.x/sub/proj")
            )

    def test_a_group_that_only_contains_gitlab_is_not_a_host(self) -> None:
        for name in ("my.gitlab-team", "gitlabs.x", "x.notgitlab"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as empty, fakes.installed(Cli()):
                self.assertIsNone(forge.named_forge(name))
                self.assertEqual(
                    forge.repo_of(f"{name}/sub/proj", "gitlab", empty), forge.Repo("gitlab", "gitlab.com", f"{name}/sub/proj")
                )
        for host, kind in (("gitlab.example.com:8443", "gitlab"), ("git.gitlab.example.com", "gitlab"), ("github.example.org", "github")):
            self.assertEqual(forge.named_forge(host), kind)

    def test_an_unknown_host_is_asked_of_gh_then_glab(self) -> None:
        cases = {  # which CLI is logged in at ghe.corp.example -> forge and slug
            "gh": ("github", "acme/widgets"),
            "glab": ("gitlab", "acme/widgets"),
        }
        for tool, (kind, slug) in cases.items():
            with self.subTest(tool=tool), tempfile.TemporaryDirectory() as empty:
                cli = Cli().on((tool, "auth", "status"), reply())
                with fakes.installed(cli):
                    got = forge.repo_of("ghe.corp.example/acme/widgets", None, empty, {}, [])
                self.assertEqual(got, forge.Repo(kind, "ghe.corp.example", slug))
                self.assertEqual(cli.hostnames[-1], "ghe.corp.example")

    def test_forge_gitlab_asks_only_glab_about_a_dotted_first_part(self) -> None:
        cli = Cli().on(("gh", "auth", "status"), reply()).on(("glab", "auth", "status"), reply())
        with tempfile.TemporaryDirectory() as empty, fakes.installed(cli):
            got = forge.repo_of("git.corp.example/g/sub/p", "gitlab", empty, {}, [])
        self.assertEqual(got, forge.Repo("gitlab", "git.corp.example", "g/sub/p"))
        self.assertEqual(cli.count("gh"), 0)

    def test_known_hosts_are_not_probed(self) -> None:
        cli = Cli()
        with tempfile.TemporaryDirectory() as empty, fakes.installed(cli):
            forge.repo_of("gitlab.com/g/sub/p", None, empty, {}, [])
            forge.repo_of("ghe.corp.example/acme/widgets", None, empty, {"GH_HOST": "ghe.corp.example"}, [])
            forge.repo_of("git.corp.example/acme/widgets", "github", empty, {}, [])
        self.assertEqual(cli.hostnames, [])

    def test_an_unreachable_host_gives_a_hint(self) -> None:
        with tempfile.TemporaryDirectory() as empty, fakes.installed(Cli()), self.assertRaises(forge.UsageError) as caught:
            forge.locate("7", "ghe.corp.example/acme/widgets", None, empty)
        self.assertIn("GH_HOST", str(caught.exception))
        self.assertIn("HOST/owner/name", str(caught.exception))

    def test_known_hosts_prefix_a_slug(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            make_checkout(root, origin="git@gitlab.example.com:me/widgets.git")
            env = {"GH_HOST": "ghe.corp.example", "GITLAB_HOST": "https://Lab.corp.example:8443/"}
            cases = {
                "gitlab.com/g/sub/p": ("gitlab", "gitlab.com", "g/sub/p"),
                "gitlab.example.net/g/sub/p": ("gitlab", "gitlab.example.net", "g/sub/p"),
                "ghe.corp.example/acme/widgets": ("github", "ghe.corp.example", "acme/widgets"),
                "lab.corp.example:8443/g/sub/p": ("gitlab", "lab.corp.example:8443", "g/sub/p"),
            }
            for arg, (kind, host, slug) in cases.items():
                with self.subTest(repo=arg):
                    self.assertEqual(forge.repo_of(arg, None, root, env), forge.Repo(kind, host, slug))

    def test_a_gitlab_root_is_not_part_of_the_slug(self) -> None:
        roots = ["example.com/gitlab"]
        with tempfile.TemporaryDirectory() as root:
            make_checkout(root, origin="https://example.com/gitlab/me/widgets.git")
            self.assertEqual(
                forge.repo_of(None, path=root, env={}, roots=roots), forge.Repo("gitlab", "example.com", "me/widgets")
            )
            self.assertEqual(
                forge.repo_of("example.com/gitlab/g/sub/p", path=root, env={}, roots=roots),
                forge.Repo("gitlab", "example.com", "g/sub/p"),
            )
            self.assertEqual(  # bare slug in a root checkout keeps the host
                forge.repo_of("g/p", path=root, env={}, roots=roots), forge.Repo("gitlab", "example.com", "g/p")
            )

    def test_the_push_remote_host_is_known(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            make_checkout(root, origin="git@git.example.com:me/widgets.git")
            self.assertEqual(
                forge.repo_of("git.example.com/g/sub/p", "gitlab", root, {}), forge.Repo("gitlab", "git.example.com", "g/sub/p")
            )
            with fakes.installed(checkout_cli()):
                self.assertEqual(
                    forge.repo_of("other.example.com/g/sub/p", "gitlab", root, {}),
                    forge.Repo("gitlab", "git.example.com", "other.example.com/g/sub/p"),
                )

    def test_forge_github_takes_any_dotted_host(self) -> None:
        with tempfile.TemporaryDirectory() as empty:
            self.assertEqual(
                forge.repo_of("git.example.com/acme/widgets", "github", empty),
                forge.Repo("github", "git.example.com", "acme/widgets"),
            )

    def test_every_github_call_uses_one_host(self) -> None:
        repo = forge.Repo("github", "ghe.example.com", "acme/widgets")
        cli = github_cli()
        with fakes.installed(cli), mock.patch.dict(os.environ, {"GH_HOST": "github.com"}):
            client = forge.GitHub(repo)
            client.exists(42)
            client.view(42)
        pr_view = next(c for c in cli.calls if c[:3] == ["gh", "pr", "view"])
        self.assertEqual(pr_view[pr_view.index("-R") + 1], "ghe.example.com/acme/widgets")
        self.assertEqual(cli.hostnames, ["ghe.example.com"])


class GitHubTests(Quiet):
    def test_view_normalizes_the_pull_request(self) -> None:
        with fakes.installed(github_cli()):
            cr = github().view(42)
        self.assertEqual(
            (cr["number"], cr["author"], cr["viewer"], cr["state"], cr["head"], cr["base"], cr["base_sha"]),
            (42, "alice", "octo-dev", "open", SHA, "main", BASE_SHA),
        )
        self.assertEqual((cr["merge_state"], cr["mergeability"]), ("BEHIND", "behind"))
        self.assertEqual(cr["unresolved"], ["https://github.com/acme/widgets/pull/42#discussion_r3001"])
        self.assertEqual([c["bot"] for c in cr["comments"]], [False, True, True])
        self.assertEqual(cr["reviews"][0]["state"], "changes_requested")
        self.assertEqual(cr["reviews"][0]["commit"], SHA)
        self.assertEqual([t["resolved"] for t in cr["threads"]], [False, True])
        self.assertEqual(cr["threads"][0]["id"], "PRRT_kwDOAbCdEf8AAAABt1")
        self.assertEqual(cr["cursor"], "2026-01-10T09:40:00Z")

    def test_view_sends_hostname_and_typed_fields(self) -> None:
        cli = github_cli()
        with fakes.installed(cli):
            forge.GitHub(forge.Repo("github", "ghe.example.com", "acme/widgets")).view(42)
        # fakes.normalize drops --hostname, so look at the raw call
        raw = []
        with mock.patch("subprocess.run", lambda argv, **kw: raw.append(argv) or reply(fixture("github/graphql_pr.json"))):
            forge.GitHub(forge.Repo("github", "ghe.example.com", "acme/widgets")).view(42)
        self.assertEqual(raw[0][:5], ["gh", "api", "--hostname", "ghe.example.com", "graphql"])
        self.assertIn("number=42", raw[0])
        self.assertEqual(raw[0][raw[0].index("number=42") - 1], "-F")
        self.assertEqual(raw[0][raw[0].index("owner=acme") - 1], "-f")

    def test_mergeability_map(self) -> None:
        for state, expected in (
            ("CLEAN", "clean"), ("HAS_HOOKS", "clean"), ("UNSTABLE", "clean"), ("BEHIND", "behind"),
            ("DIRTY", "conflict"), ("BLOCKED", "blocked"), ("DRAFT", "blocked"), ("UNKNOWN", "unknown"),
        ):
            data = fixture_json("github/graphql_pr.json")
            data["data"]["repository"]["pullRequest"]["mergeStateStatus"] = state
            with self.subTest(state=state), fakes.installed(Cli().on(api("graphql"), reply(json.dumps(data)))):
                cr = github().view(42)
                self.assertEqual((cr["merge_state"], cr["mergeability"]), (state, expected))

    def test_ghost_author_and_missing_base(self) -> None:
        data = fixture_json("github/graphql_pr.json")
        pr = data["data"]["repository"]["pullRequest"]
        pr["author"], pr["baseRef"] = None, None
        pr["comments"]["nodes"][0]["author"] = None
        with fakes.installed(Cli().on(api("graphql"), reply(json.dumps(data)))):
            cr = github().view(42)
        self.assertEqual((cr["author"], cr["base_sha"], cr["comments"][0]["author"]), ("ghost", None, "ghost"))

    def test_view_reports_head_repo_and_auto_merge(self) -> None:
        with fakes.installed(github_cli()):
            cr = github().view(42)
        self.assertEqual(
            (cr["head_ref"], cr["head_repo"], cr["is_cross_repo"], cr["auto_merge"], cr["draft"]),
            ("widget-cache", "github.com/alice/widgets", True, True, False),
        )

    def test_view_same_repo_deleted_fork_and_no_auto_merge(self) -> None:
        data = fixture_json("github/graphql_pr.json")
        pr = data["data"]["repository"]["pullRequest"]
        pr.update(isCrossRepository=False, headRepository=None, autoMergeRequest=None, isDraft=True)
        with fakes.installed(Cli().on(api("graphql"), reply(json.dumps(data)))):
            cr = github().view(42)
        self.assertEqual((cr["head_repo"], cr["is_cross_repo"], cr["auto_merge"], cr["draft"]), (None, False, False, True))

    def test_view_rest_fallback_has_the_new_fields(self) -> None:
        cli = github_cli()
        cli.handlers.insert(0, (api("graphql"), reply(stderr="RATE_LIMITED", code=1)))
        with fakes.installed(cli):
            cr = github().view(42)
        self.assertEqual(
            (cr["head_ref"], cr["head_repo"], cr["is_cross_repo"], cr["auto_merge"], cr["draft"]),
            ("widget-cache", "github.com/alice/widgets", True, True, True),
        )

    def test_view_falls_back_to_rest_on_a_rate_limit(self) -> None:
        cli = github_cli()
        cli.handlers.insert(0, (api("graphql"), reply(stderr="GraphQL: API rate limit already exceeded for user ID 1", code=1)))
        with fakes.installed(cli):
            cr = github().view(42)
        self.assertTrue(cr["partial"])
        self.assertEqual((cr["head"], cr["base"], cr["state"], cr["viewer"]), (SHA, "main", "open", "octo-dev"))
        self.assertEqual((cr["merge_state"], cr["mergeability"], cr["base_sha"]), ("CLEAN", "clean", None))

    def test_view_without_fallback_raises(self) -> None:
        cli = Cli().on(api("graphql"), reply(stderr="API rate limit exceeded", code=1))
        with fakes.installed(cli), self.assertRaises(forge.ForgeError) as caught:
            github().view(42, fallback=False)
        self.assertTrue(caught.exception.transient)

    def test_merged_pull_request_over_rest(self) -> None:
        data = fixture_json("github/pull_rest.json")
        data.update(state="closed", merged=True)
        cli = github_cli()
        cli.handlers.insert(0, (api("repos/acme/widgets/pulls/42"), reply(json.dumps(data))))
        cli.handlers.insert(0, (api("graphql"), reply(stderr="RATE_LIMITED", code=1)))
        with fakes.installed(cli):
            self.assertEqual(github().view(42)["state"], "merged")

    def test_checks_collapse_duplicates_and_accept_exit_8(self) -> None:
        with fakes.installed(github_cli()):
            checks = github().checks(42)
        self.assertEqual({n: c["bucket"] for n, c in checks.items()}, {"build": "pass", "test (3.10)": "fail", "lint": "pending", "CodeRabbit": "pass"})

    def test_checks_accept_exit_1(self) -> None:
        cli = Cli().on(("gh", "pr", "checks"), reply(fixture("github/pr_checks.json"), code=1))
        with fakes.installed(cli):
            self.assertIn("lint", github().checks(42))

    def test_no_checks_reported(self) -> None:
        cli = Cli().on(("gh", "pr", "checks"), reply(stderr="no checks reported on the 'x' branch", code=1))
        with fakes.installed(cli):
            self.assertEqual(github().checks(42), {})

    def test_checks_error(self) -> None:
        cli = Cli().on(("gh", "pr", "checks"), reply(stderr="GraphQL: Could not resolve to a PullRequest", code=1))
        with fakes.installed(cli), self.assertRaises(forge.ForgeError):
            github().checks(42)

    def test_checks_retry_transient_failures(self) -> None:
        answers = [reply(stderr="HTTP 502: Bad Gateway", code=1), reply(fixture("github/pr_checks.json"))]
        cli = Cli().on(("gh", "pr", "checks"), lambda *_: answers.pop(0))
        with fakes.installed(cli):
            self.assertEqual(len(github().checks(42)), 4)
        self.assertEqual(cli.count("gh", "pr", "checks"), 2)

    def test_checks_rest_fallback(self) -> None:
        cli = github_cli()
        cli.handlers.insert(0, (("gh", "pr", "checks"), reply(stderr="API rate limit exceeded", code=1)))
        with fakes.installed(cli):
            checks = github().checks(42, SHA, fallback=True)
            self.assertEqual(checks["build"]["bucket"], "pass")
            self.assertTrue(checks)
            with self.assertRaises(forge.ForgeError):
                github().checks(42, SHA, fallback=False)

    def test_check_run_buckets(self) -> None:
        runs = fixture_json("github/check_runs.json")
        names = {r["name"]: (r["status"], r.get("conclusion")) for r in runs["check_runs"]}
        with fakes.installed(github_cli()):
            result = github().check_runs(SHA)
        for name, (status, conclusion) in names.items():
            expected = "pending" if status != "completed" else {"success": "pass", "neutral": "pass", "skipped": "skipping", "cancelled": "cancel"}.get(conclusion or "", "fail")
            self.assertEqual(result[name]["bucket"], expected, name)

    def test_required_checks_from_rules_and_protection(self) -> None:
        with fakes.installed(github_cli()):
            self.assertEqual(github().required_checks("main"), {"build", "test (3.10)", "lint", "docs"})

    def test_required_checks_ignore_404_and_log_other_errors(self) -> None:
        cli = Cli().on(api("repos/acme/widgets/rules/branches/main"), reply(stderr="gh: Not Found (HTTP 404)", code=1))
        cli.on(api("repos/acme/widgets/branches/main/protection/required_status_checks"), reply(stderr="gh: Unprocessable (HTTP 422)", code=1))
        logged: list[str] = []
        with fakes.installed(cli), mock.patch.object(forge, "log", logged.append):
            self.assertEqual(github().required_checks("main"), set())
        self.assertEqual(len(logged), 1)
        self.assertIn("HTTP 422", logged[0])

    def test_required_checks_are_quiet_when_protection_needs_a_paid_plan(self) -> None:
        upgrade = "gh: Upgrade to GitHub Pro or make this repository public to enable this feature. (HTTP 403)"
        cli = Cli().on(api("repos/acme/widgets/rules/branches/main"), reply(stderr=upgrade, code=1))
        cli.on(api("repos/acme/widgets/branches/main/protection/required_status_checks"), reply(stderr=upgrade, code=1))
        logged: list[str] = []
        with fakes.installed(cli), mock.patch.object(forge, "log", logged.append):
            self.assertEqual(github().required_checks("main"), set())
        self.assertEqual(logged, [])

    def test_files_compare_and_behind_by(self) -> None:
        with fakes.installed(github_cli()):
            self.assertEqual(github().files(42), ["src/cache.py", "tests/test_cache.py"])
            self.assertEqual(github().compare(SHA, BASE_SHA), ["src/cache.py", "docs/usage.md"])
            self.assertEqual(github().behind_by(BASE_SHA, SHA), 3)

    def test_touched(self) -> None:
        with fakes.installed(github_cli()):
            self.assertEqual(github().touched(42), {"files": ["src/cache.py"], "base_sha": BASE_SHA})

    def test_exists(self) -> None:
        with fakes.installed(github_cli()):
            github().exists(42)
        with fakes.installed(Cli().on(("gh", "pr", "view"), reply(stderr="Could not resolve to a PullRequest", code=1))):
            with self.assertRaises(forge.ForgeError) as caught:
                github().exists(42)
        self.assertFalse(caught.exception.transient)

    def test_target_always_carries_the_host(self) -> None:
        self.assertEqual(github().target, "github.com/acme/widgets")

    def test_ghe_target(self) -> None:
        self.assertEqual(forge.GitHub(forge.Repo("github", "ghe.example.com", "acme/widgets")).target, "ghe.example.com/acme/widgets")

    def test_create(self) -> None:
        cli = Cli().on(("gh", "pr", "create"), reply("Creating pull request\nhttps://github.com/acme/widgets/pull/43\n"))
        with fakes.installed(cli):
            url = github().create("Add docs", "Body", "main", "docs", True)
        self.assertEqual(url, "https://github.com/acme/widgets/pull/43")
        self.assertEqual(
            cli.calls[0],
            ["gh", "pr", "create", "-R", "github.com/acme/widgets", "--title", "Add docs", "--body-file", "-", "--base", "main", "--head", "docs", "--draft"],
        )
        self.assertEqual(cli.inputs[0], "Body")

    def test_comment_and_reply(self) -> None:
        cli = Cli().on(("gh", "pr", "comment"), reply("https://github.com/acme/widgets/pull/42#issuecomment-9\n"))
        cli.on(api("graphql"), reply('{"data": {"addPullRequestReviewThreadReply": {"comment": {"url": "https://x/r1"}}}}'))
        with fakes.installed(cli):
            self.assertEqual(github().comment(42, "Hello"), "https://github.com/acme/widgets/pull/42#issuecomment-9")
            self.assertEqual(github().comment(42, "Hi", "PRRT_1"), "https://x/r1")
        self.assertEqual(cli.calls[0], ["gh", "pr", "comment", "42", "-R", "github.com/acme/widgets", "--body-file", "-"])
        self.assertIn("thread=PRRT_1", cli.calls[1])
        self.assertIn("body=Hi", cli.calls[1])

    def test_resolve(self) -> None:
        cli = Cli().on(api("graphql"), reply('{"data": {"resolveReviewThread": {"thread": {"isResolved": true}}}}'))
        with fakes.installed(cli):
            github().resolve(42, "PRRT_1")
        self.assertIn("thread=PRRT_1", cli.calls[0])
        self.assertTrue(any("resolveReviewThread" in part for part in cli.calls[0]))

    def test_rate(self) -> None:
        with fakes.installed(github_cli()):
            rate = github().rate()
        self.assertEqual((rate["graphql"]["remaining"], rate["rest"]["remaining"]), (10, 4988))


class GitLabTests(Quiet):
    def test_view_normalizes_the_merge_request(self) -> None:
        with fakes.installed(gitlab_cli()):
            cr = gitlab().view(42)
        self.assertEqual(
            (cr["number"], cr["author"], cr["viewer"], cr["state"], cr["head"], cr["base"], cr["base_sha"]),
            (42, "alice", "octo-dev", "open", SHA, "main", BASE_SHA),
        )
        self.assertEqual((cr["merge_state"], cr["mergeability"]), ("BEHIND", "behind"))
        self.assertEqual(cr["reviews"], [])

    def test_view_skips_system_notes_and_sorts_comments_from_threads(self) -> None:
        with fakes.installed(gitlab_cli()):
            cr = gitlab().view(42)
        self.assertEqual([c["id"] for c in cr["comments"]], ["5101", "5103"])
        self.assertEqual([c["bot"] for c in cr["comments"]], [False, True])
        self.assertEqual([t["id"][:2] for t in cr["threads"]], ["d4", "e5"])
        self.assertEqual([t["resolved"] for t in cr["threads"]], [False, True])
        self.assertEqual(cr["unresolved"], ["https://gitlab.example.com/acme/widgets/-/merge_requests/42#note_5104"])
        self.assertEqual(cr["cursor"], "2026-01-10T09:40:00.000Z")
        self.assertEqual(cr["comments"][0]["url"], "https://gitlab.example.com/acme/widgets/-/merge_requests/42#note_5101")

    def test_thread_resolved_needs_every_resolvable_note(self) -> None:
        pages = fixture_json("gitlab/discussions_page2.json")
        pages[1]["notes"][0]["resolved"] = True  # first note resolved, a later one not
        pages[1]["notes"].append({**pages[1]["notes"][0], "id": 5107, "resolved": False})
        cli = gitlab_cli()
        cli.handlers.insert(0, (glab(MR + "/discussions?per_page=100"), reply(json.dumps(pages))))
        with fakes.installed(cli):
            self.assertFalse(gitlab().view(42)["threads"][0]["resolved"])

    def test_system_only_discussion_is_dropped(self) -> None:
        pages = fixture_json("gitlab/discussions_page1.json")
        cli = gitlab_cli()
        cli.handlers.insert(0, (glab(MR + "/discussions?per_page=100"), reply(json.dumps([pages[1]]))))
        with fakes.installed(cli):
            cr = gitlab().view(42)
        self.assertEqual((cr["comments"], cr["threads"], cr["cursor"]), ([], [], None))

    def test_merge_status_mapping(self) -> None:
        for status, state, mergeability in (
            ("mergeable", "CLEAN", "clean"), ("need_rebase", "BEHIND", "behind"), ("conflict", "DIRTY", "conflict"),
            ("ci_must_pass", "BLOCKED", "blocked"), ("not_approved", "BLOCKED", "blocked"),
            ("discussions_not_resolved", "BLOCKED", "blocked"), ("draft_status", "DRAFT", "blocked"),
            ("checking", "UNKNOWN", "unknown"), ("unchecked", "UNKNOWN", "unknown"),
        ):
            data = fixture_json("gitlab/mr.json")
            data["detailed_merge_status"] = status
            cli = gitlab_cli()
            cli.handlers.insert(0, (glab(MR), reply(json.dumps(data))))
            with self.subTest(status=status), fakes.installed(cli):
                cr = gitlab().view(42)
                self.assertEqual((cr["merge_state"], cr["mergeability"]), (state, mergeability))

    def test_has_conflicts_wins(self) -> None:
        data = fixture_json("gitlab/mr.json")
        data.update(detailed_merge_status="checking", has_conflicts=True)
        cli = gitlab_cli()
        cli.handlers.insert(0, (glab(MR), reply(json.dumps(data))))
        with fakes.installed(cli):
            self.assertEqual(gitlab().view(42)["mergeability"], "conflict")

    def test_merged_and_closed_states(self) -> None:
        for raw, expected in (("merged", "merged"), ("closed", "closed"), ("opened", "open"), ("locked", "open")):
            data = fixture_json("gitlab/mr.json")
            data["state"] = raw
            cli = gitlab_cli()
            cli.handlers.insert(0, (glab(MR), reply(json.dumps(data))))
            with self.subTest(raw=raw), fakes.installed(cli):
                self.assertEqual(gitlab().view(42)["state"], expected)

    def test_view_encodes_the_project_and_passes_the_host(self) -> None:
        cli = gitlab_cli()
        with fakes.installed(cli), mock.patch("forge.run", wraps=forge.run) as spy:
            gitlab().view(42)
        for call in spy.call_args_list:
            argv = call.args[0]
            if argv[4] in ("user", "projects/78"):
                continue
            self.assertEqual(argv[:4], ["glab", "api", "--hostname", "gitlab.example.com"])
            self.assertIn("acme%2Fwidgets", argv[4])

    def test_checks_from_paginated_jobs(self) -> None:
        with fakes.installed(gitlab_cli()):
            checks = gitlab().checks(42, SHA)
        self.assertEqual(
            {n: c["bucket"] for n, c in checks.items()},
            {"build": "pass", "test": "fail", "lint": "pass", "deploy": "skipping", "docs": "pending"},
        )

    def test_checks_look_up_the_head_when_not_given(self) -> None:
        cli = gitlab_cli()
        with fakes.installed(cli):
            self.assertIn("test", gitlab().checks(42))

    def test_checks_for_a_head_without_a_pipeline(self) -> None:
        with fakes.installed(gitlab_cli()):
            self.assertEqual(gitlab().checks(42, "ffffffffffffffffffffffffffffffffffffffff"), {})

    def test_failed_pipeline_without_a_failed_job(self) -> None:
        pipelines = fixture_json("gitlab/pipelines.json")
        cli = gitlab_cli()
        cli.handlers.insert(0, (glab("projects/77/pipelines/3002/jobs?per_page=100"), reply(fixture("gitlab/jobs_page1.json").replace("failed", "success"))))
        with fakes.installed(cli):
            checks = gitlab().checks(42, SHA)
        self.assertEqual(checks["pipeline"]["bucket"], "fail")
        self.assertEqual(pipelines[0]["status"], "failed")

    def test_fork_mr_reads_jobs_from_the_pipelines_own_project(self) -> None:
        mr = fixture_json("gitlab/mr.json")
        mr["source_project_id"] = 91
        pipelines = fixture_json("gitlab/pipelines.json")
        for pipeline in pipelines:
            pipeline["project_id"] = 91
        cli = gitlab_cli()
        cli.handlers.insert(0, (glab(MR + "/pipelines"), reply(json.dumps(pipelines))))
        cli.handlers.insert(0, (glab(MR), reply(json.dumps(mr))))
        cli.handlers.insert(0, (glab("projects/77/pipelines/3002/jobs?per_page=100"), reply(stderr="404 Not Found", code=1)))
        cli.handlers.insert(0, (glab("projects/91/pipelines/3002/jobs?per_page=100"), reply(fixture("gitlab/jobs_page1.json") + fixture("gitlab/jobs_page2.json"))))
        cli.on(glab("projects/91/pipelines/3002/bridges?per_page=100"), reply("[]"))
        with fakes.installed(cli):
            checks = gitlab().checks(42)
        self.assertEqual({row["bucket"] for row in checks.values()} & {"fail", "pass"}, {"fail", "pass"})

    def test_pipeline_without_jobs(self) -> None:
        cli = gitlab_cli()
        cli.handlers.insert(0, (glab("projects/77/pipelines/3002/jobs?per_page=100"), reply("[]")))
        with fakes.installed(cli):
            self.assertEqual(gitlab().checks(42, SHA)["pipeline"]["bucket"], "fail")

    def test_files_compare_and_behind_by(self) -> None:
        with fakes.installed(gitlab_cli()):
            self.assertEqual(gitlab().files(42), ["src/cache.py", "tests/test_cache.py"])
            self.assertEqual(gitlab().compare(SHA, BASE_SHA), ["docs/old.md", "docs/usage.md", "src/cache.py"])
            self.assertEqual(gitlab().behind_by(BASE_SHA, SHA), 3)

    def test_touched(self) -> None:
        with fakes.installed(gitlab_cli()):
            self.assertEqual(gitlab().touched(42), {"files": ["src/cache.py"], "base_sha": BASE_SHA})

    def test_exists(self) -> None:
        with fakes.installed(gitlab_cli()):
            gitlab().exists(42)
        with fakes.installed(Cli().on(glab(MR), reply(stderr="404 Not Found", code=1))):
            with self.assertRaises(forge.ForgeError) as caught:
                gitlab().exists(42)
        self.assertFalse(caught.exception.transient)

    def test_create(self) -> None:
        cli = gitlab_cli()
        with fakes.installed(cli):
            url = gitlab().create("Add widget docs", "Body", "main", "docs", True)
        self.assertEqual(url, "https://gitlab.example.com/acme/widgets/-/merge_requests/43")
        call = next(c for c in cli.calls if "-X" in c)
        self.assertEqual(call[:3], ["glab", "api", "projects/acme%2Fwidgets/merge_requests"])
        body = json.loads(cli.inputs[cli.calls.index(call)])
        self.assertEqual(body, {"source_branch": "docs", "title": "Draft: Add widget docs", "description": "Body", "target_branch": "main"})

    def test_create_defaults_the_target_branch(self) -> None:
        cli = gitlab_cli()
        with fakes.installed(cli):
            gitlab().create("T", "B", None, "docs", False)
        body = json.loads(next(i for c, i in zip(cli.calls, cli.inputs) if "-X" in c))
        self.assertEqual((body["title"], body["target_branch"]), ("T", "main"))

    def test_comment_and_reply(self) -> None:
        cli = gitlab_cli()
        cli.on(glab(MR + "/discussions/d4e5/notes", "-X", "POST"), reply(fixture("gitlab/note.json")))
        with fakes.installed(cli):
            self.assertEqual(gitlab().comment(42, "Thanks"), "https://gitlab.example.com/acme/widgets/-/merge_requests/42#note_5105")
            self.assertEqual(gitlab().comment(42, "Thanks", "d4e5"), "https://gitlab.example.com/acme/widgets/-/merge_requests/42#note_5105")
        posts = [(c, i) for c, i in zip(cli.calls, cli.inputs) if "-X" in c]
        self.assertEqual(posts[0][0][2], MR + "/notes")
        self.assertEqual(posts[1][0][2], MR + "/discussions/d4e5/notes")
        self.assertEqual(json.loads(posts[0][1]), {"body": "Thanks"})

    def test_resolve(self) -> None:
        cli = gitlab_cli()
        cli.on(glab(MR + "/discussions/d4e5", "-X", "PUT"), reply("{}"))
        with fakes.installed(cli):
            gitlab().resolve(42, "d4e5")
        call = next(c for c in cli.calls if "-X" in c)
        self.assertEqual((call[2], call[call.index("-X") + 1]), (MR + "/discussions/d4e5", "PUT"))
        self.assertEqual(json.loads(cli.inputs[cli.calls.index(call)]), {"resolved": True})

    def test_rate_from_headers(self) -> None:
        with fakes.installed(gitlab_cli()):
            self.assertEqual(
                gitlab().rate(),
                {"forge": "gitlab", "host": "gitlab.example.com", "limited": True, "limit": 2000, "remaining": 10, "reset": 1767225900},
            )

    def test_view_reports_head_repo_and_auto_merge(self) -> None:
        with fakes.installed(gitlab_cli()):
            cr = gitlab().view(42)
        self.assertEqual(
            (cr["head_ref"], cr["head_repo"], cr["is_cross_repo"], cr["auto_merge"], cr["draft"]),
            ("widget-cache", "gitlab.example.com/alice/widgets", True, True, False),
        )

    def test_view_same_project_and_unreadable_fork(self) -> None:
        mr = fixture_json("gitlab/mr.json")
        mr.update(source_project_id=77, merge_when_pipeline_succeeds=False, auto_merge_enabled=True, draft=True)
        cli = gitlab_cli()
        cli.handlers.insert(0, (glab(MR), reply(json.dumps(mr))))
        with fakes.installed(cli):
            cr = gitlab().view(42)
        self.assertEqual(
            (cr["head_repo"], cr["is_cross_repo"], cr["auto_merge"], cr["draft"]),
            ("gitlab.example.com/acme/widgets", False, True, True),
        )
        cli = gitlab_cli()
        cli.handlers.insert(0, (glab("projects/78"), reply(stderr="404 Not Found", code=1)))
        with fakes.installed(cli):
            cr = gitlab().view(42)
        self.assertEqual((cr["head_repo"], cr["is_cross_repo"]), (None, True))

    def test_rest_view_of_a_deleted_fork_is_cross_repo(self) -> None:
        pr = {
            "html_url": "u", "title": "t", "user": {"login": "a"}, "state": "open",
            "head": {"sha": "h", "ref": "r", "repo": None},
            "base": {"ref": "main", "repo": {"full_name": "acme/widgets"}},
        }
        proc = subprocess.CompletedProcess([], 0, json.dumps(pr), "")
        gh = github()
        with mock.patch.object(gh, "api", side_effect=[proc, subprocess.CompletedProcess([], 0, '{"login": "me"}', "")]):
            cr = gh.view_rest(7)
        self.assertEqual((cr["head_repo"], cr["is_cross_repo"]), (None, True))

    def test_rate_when_the_limit_is_used_up(self) -> None:
        cli = Cli().on(glab("projects/acme%2Fwidgets", "--include"), reply(fixture("gitlab/project_headers_429.txt"), stderr="glab: 429 Too Many Requests (HTTP 429)", code=1))
        with fakes.installed(cli):
            rate = gitlab().rate()
        self.assertEqual(rate, {
            "forge": "gitlab", "host": "gitlab.example.com", "limited": True,
            "limit": 2000, "remaining": 0, "reset": 1767225900, "retry_after": rate["retry_after"],
        })
        self.assertEqual(cli.count("glab"), 1)  # no retries

    def test_rate_429_with_retry_after_only(self) -> None:
        text = "HTTP/2.0 429 Too Many Requests\nRetry-After: 30\n\n"
        with fakes.installed(Cli().on(glab("projects/acme%2Fwidgets", "--include"), reply(text, stderr="HTTP 429", code=1))):
            rate = gitlab().rate()
        self.assertEqual((rate["remaining"], rate["retry_after"], rate["limit"]), (0, 30, None))
        self.assertGreater(rate["reset"], 1700000000)

    def test_rate_other_failures_still_raise(self) -> None:
        with fakes.installed(Cli().on(glab("projects/acme%2Fwidgets", "--include"), reply(stderr="404 Not Found", code=1))):
            with self.assertRaises(forge.ForgeError):
                gitlab().rate()

    def test_rate_404_with_429_in_the_path_is_not_limited(self) -> None:
        cli = Cli().on(
            glab("projects/acme%2Fwidgets", "--include"),
            reply("HTTP/2.0 404 Not Found\n\n", stderr="glab: 404 Not Found for projects/429 (HTTP 404)", code=1),
        )
        with fakes.installed(cli):
            with self.assertRaises(forge.ForgeError):
                gitlab().rate()

    def test_rate_retries_a_502_then_succeeds(self) -> None:
        answers = [
            reply(stderr="glab: 502 Bad Gateway (HTTP 502)", code=1),
            reply(fixture("gitlab/project_headers_unlimited.txt")),
        ]
        cli = Cli().on(glab("projects/acme%2Fwidgets", "--include"), lambda _argv, _input: answers.pop(0))
        with fakes.installed(cli):
            self.assertFalse(gitlab().rate()["limited"])
        self.assertEqual(cli.count("glab"), 2)

    def test_rate_without_headers(self) -> None:
        cli = Cli().on(glab("projects/acme%2Fwidgets", "--include"), reply(fixture("gitlab/project_headers_unlimited.txt")))
        with fakes.installed(cli):
            self.assertEqual(gitlab().rate(), {"forge": "gitlab", "host": "gitlab.example.com", "limited": False})


class HelperTests(Quiet):
    def checks(self, **buckets: str):
        return {name: {"name": name, "bucket": bucket} for name, bucket in buckets.items()}

    def test_rollup(self) -> None:
        self.assertEqual(forge.rollup({}), "none")
        self.assertEqual(forge.rollup(self.checks(a="pass", b="skipping")), "pass")
        self.assertEqual(forge.rollup(self.checks(a="pass", b="pending")), "pending")
        self.assertEqual(forge.rollup(self.checks(a="pending", b="fail")), "fail")
        self.assertEqual(forge.rollup(self.checks(a="cancel")), "fail")

    def test_rollup_gates_on_required_checks(self) -> None:
        checks = self.checks(a="pass", b="fail")
        self.assertEqual(forge.rollup(checks, {"a"}), "pass")
        self.assertEqual(forge.rollup(checks, {"a", "missing"}), "pending")
        self.assertEqual(forge.rollup({}, {"a"}), "pending")

    def test_new_comments(self) -> None:
        with fakes.installed(github_cli()):
            cr = github().view(42)
        everything = forge.new_comments(cr, None)
        self.assertEqual([c["author"] for c in everything], ["bob", "greptile-apps", "vercel", "bob", "bob", "bob"][: len(everything)])
        self.assertNotIn("alice", {c["author"] for c in everything})
        self.assertNotIn("octo-dev", {c["author"] for c in everything})
        later = forge.new_comments(cr, "2026-01-10T09:31:00Z")
        self.assertEqual([c["created"] for c in later], ["2026-01-10T09:32:00Z", "2026-01-10T09:33:00Z"])
        self.assertEqual([c["author"] for c in forge.new_comments(cr, "2026-01-10T09:31:00Z", skip=["bob"])], ["alice"])

    def test_review_without_a_body_is_not_a_comment(self) -> None:
        with fakes.installed(github_cli()):
            cr = github().view(42)
        urls = [c["url"] for c in forge.new_comments(cr, None)]
        self.assertNotIn("https://github.com/acme/widgets/pull/42#pullrequestreview-2002", urls)
        self.assertIn("https://github.com/acme/widgets/pull/42#pullrequestreview-2001", urls)

    def test_when_handles_both_timestamp_styles_and_garbage(self) -> None:
        self.assertEqual(forge.when("2026-01-10T09:15:00Z"), forge.when("2026-01-10T09:15:00.000Z"))
        self.assertLess(forge.when(None), forge.when("2026-01-10T09:15:00Z"))
        self.assertLess(forge.when("nonsense"), forge.when("2026-01-10T09:15:00Z"))

    def test_json_values(self) -> None:
        self.assertEqual(forge.json_values("[1,2][3]"), [1, 2, 3])
        self.assertEqual(forge.json_values('{"a": 1}'), {"a": 1})
        self.assertIsNone(forge.json_values(""))

    def test_run_gives_up_after_five_transient_failures(self) -> None:
        cli = Cli().on(("gh",), reply(stderr="HTTP 503", code=1))
        with fakes.installed(cli, forge), self.assertRaises(forge.ForgeError) as caught:
            forge.run(["gh", "api", "x"])
        self.assertTrue(caught.exception.transient)
        self.assertEqual(len(cli.calls), 5)

    def test_run_reports_a_missing_cli(self) -> None:
        def missing(*_a, **_k):
            raise FileNotFoundError
        with mock.patch("subprocess.run", missing), self.assertRaises(forge.ForgeError) as caught:
            forge.run(["glab", "api", "x"])
        self.assertIn("glab is not installed", str(caught.exception))

    def test_bot_like(self) -> None:
        for login in ("renovate[bot]", "ci-bot", "project_12_bot_3f2a"):
            self.assertTrue(forge.bot_like(login), login)
        self.assertFalse(forge.bot_like("alice"))
        self.assertFalse(forge.bot_like("abbott"))


class CliTests(Quiet):
    def call(self, cli: Cli, *argv: str, stdin: str = "") -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with fakes.installed(cli), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch.object(sys, "stdin", io.StringIO(stdin)):
            code = forge.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    GH = ("--repo", "acme/widgets", "--forge", "github")
    GL = ("--repo", "acme/widgets", "--forge", "gitlab", "--path", str(HERE))

    def test_view_json(self) -> None:
        code, out, _ = self.call(github_cli(), "view", "42", *self.GH, "--since", "2026-01-10T09:31:00Z")
        data = json.loads(out)
        self.assertEqual(code, 0)
        self.assertEqual(data["checks"]["state"], "fail")
        self.assertEqual(data["checks"]["required"], ["build", "docs", "lint", "test (3.10)"])
        self.assertEqual(len(data["new_comments"]), 2)
        self.assertEqual(data["cursor"], "2026-01-10T09:40:00Z")

    def test_view_gitlab(self) -> None:
        code, out, _ = self.call(gitlab_cli(), "view", "https://gitlab.example.com/acme/widgets/-/merge_requests/42")
        data = json.loads(out)
        self.assertEqual((code, data["mergeability"], data["checks"]["state"]), (0, "behind", "fail"))
        self.assertEqual(data["checks"]["required"], [])

    def test_checks_exit_code_is_zero_while_pending(self) -> None:
        code, out, _ = self.call(github_cli(), "checks", "42", *self.GH)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["state"], "fail")

    def test_compare_and_old_new(self) -> None:
        code, out, _ = self.call(github_cli(), "compare", "42", *self.GH)
        self.assertEqual((code, json.loads(out)["files"]), (0, ["src/cache.py"]))
        code, out, _ = self.call(github_cli(), "compare", "42", *self.GH, "--old", SHA, "--new", BASE_SHA)
        self.assertEqual(json.loads(out)["files"], ["src/cache.py", "docs/usage.md"])
        code, _, err = self.call(github_cli(), "compare", "42", *self.GH, "--old", SHA)
        self.assertEqual(code, 2)
        self.assertIn("--old and --new", err)

    def test_comment_reads_stdin(self) -> None:
        cli = Cli().on(("gh", "pr", "comment"), reply("https://github.com/acme/widgets/pull/42#issuecomment-9\n"))
        code, out, _ = self.call(cli, "comment", "42", "--body-file", "-", *self.GH, stdin="From stdin")
        self.assertEqual((code, json.loads(out)), (0, {"url": "https://github.com/acme/widgets/pull/42#issuecomment-9"}))
        self.assertEqual(cli.inputs[-1], "From stdin")

    def test_create_and_resolve_and_rate(self) -> None:
        cli = Cli().on(("gh", "pr", "create"), reply("https://github.com/acme/widgets/pull/43\n"))
        with tempfile.TemporaryDirectory() as root:
            body = Path(root, "body.md")
            body.write_text("Body", encoding="utf-8")
            code, out, _ = self.call(cli, "create", "--title", "T", "--body-file", str(body), *self.GH, "--path", root)
        self.assertEqual((code, json.loads(out)), (0, {"url": "https://github.com/acme/widgets/pull/43"}))
        code, out, _ = self.call(github_cli().on(api("graphql"), reply("{}")), "resolve", "42", "PRRT_1", *self.GH)
        self.assertEqual(json.loads(out), {"resolved": "PRRT_1"})
        code, out, _ = self.call(gitlab_cli(), "rate", *self.GL)
        self.assertEqual(json.loads(out)["remaining"], 10)

    def test_errors_exit_1_and_bad_input_exits_2(self) -> None:
        cli = Cli().on(("gh", "pr", "checks"), reply(stderr="boom", code=1))
        code, _, err = self.call(cli, "checks", "42", *self.GH)
        self.assertEqual(code, 1)
        self.assertIn("forge:", err)
        code, _, err = self.call(Cli(), "view", "not-a-number", *self.GH)
        self.assertEqual(code, 2)
        self.assertIn("not a PR number", err)


class Utf8Tests(unittest.TestCase):
    """Real processes with stdin and stdout as pipes and no UTF-8 setting in the
    environment, the way Claude Code's Monitor tool runs a script on Windows."""

    TEXT = "ship it \U0001F680 café — 日本語"

    def child(self, code: str, stdin: bytes = b"") -> subprocess.CompletedProcess[bytes]:
        env = {k: v for k, v in os.environ.items() if k not in ("PYTHONUTF8", "PYTHONIOENCODING")}
        return subprocess.run(
            [sys.executable, "-c", code], input=stdin, capture_output=True, env=env, cwd=str(HERE.parent), timeout=60,
        )

    def test_read_body_decodes_piped_stdin_as_utf8(self) -> None:
        code = "import sys, forge; sys.stdout.buffer.write(forge.read_body('-').encode('utf-8'))"
        proc = self.child(code, self.TEXT.encode("utf-8"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.decode("utf-8"), self.TEXT)

    def test_read_body_turns_crlf_from_stdin_into_lf(self) -> None:
        code = "import sys, forge; sys.stdout.buffer.write(forge.read_body('-').encode('utf-8'))"
        proc = self.child(code, b"line one\r\nline two\r\n")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout, b"line one\nline two\n")

    def test_use_utf8_lets_a_pipe_carry_any_character(self) -> None:
        code = f"import forge; forge.use_utf8(); print({self.TEXT!a})"
        proc = self.child(code)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.decode("utf-8").strip(), self.TEXT)

    def test_use_utf8_replaces_what_cannot_be_encoded(self) -> None:
        code = "import forge; forge.use_utf8(); print('a\\ud800b')"
        proc = self.child(code)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.decode("utf-8").strip(), "a?b")


if __name__ == "__main__":
    unittest.main()
