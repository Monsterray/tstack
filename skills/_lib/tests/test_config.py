"""Tests for config.py. No network; config files live in temp directories."""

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

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import config  # noqa: E402

needs_toml = unittest.skipIf(config.tomllib is None, "reading TOML needs Python 3.11+")


class ConfigCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        env = {
            "HOME": str(self.home), "USERPROFILE": str(self.home),
            "XDG_CONFIG_HOME": str(self.home / "xdg"), "APPDATA": str(self.home / "appdata"),
        }
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)

    def user_dir(self) -> Path:
        base = self.home / ("appdata" if os.name == "nt" else "xdg")
        return base / "tstack"

    def write_user(self, text: str) -> Path:
        path = self.user_dir() / "config.toml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
        return path

    def write_repo(self, text: str) -> Path:
        path = self.repo / ".tstack.toml"
        path.write_text(text, encoding="utf-8", newline="\n")
        return path

    def run_cli(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = config.main([*argv, "--path", str(self.repo)])
        return code, out.getvalue(), err.getvalue()


class Defaults(ConfigCase):
    def test_no_files_gives_defaults_silently(self) -> None:
        code, out, err = self.run_cli("show")
        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        shown = json.loads(out)
        self.assertEqual(shown["files"], [])
        self.assertEqual(shown["settings"]["merge"], "ask")
        self.assertEqual(shown["settings"]["reviewer"], {"model": "gpt-sol"})
        self.assertEqual(shown["settings"]["routes"], {})

    def test_get_prints_json(self) -> None:
        code, out, _ = self.run_cli("get", "council.members")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out), ["claude-opus", "gpt-sol", "gemini-pro"])

    def test_unknown_key_exits_2(self) -> None:
        code, _, err = self.run_cli("get", "nope.x")
        self.assertEqual(code, 2)
        self.assertIn("nope.x", err)

    def test_user_path_follows_platform(self) -> None:
        expected = self.home / ("appdata" if os.name == "nt" else "xdg") / "tstack" / "config.toml"
        self.assertEqual(config.user_file(), expected)

    @unittest.skipIf(os.name == "nt", "Unix fallback")
    def test_home_config_without_xdg(self) -> None:
        with mock.patch.dict(os.environ):
            os.environ.pop("XDG_CONFIG_HOME")
            self.assertEqual(config.user_file(), Path.home() / ".config" / "tstack" / "config.toml")


@needs_toml
class Reading(ConfigCase):
    def test_user_file_overrides_defaults(self) -> None:
        path = self.write_user('merge = "never"\n[council]\nmembers = ["a", "b"]\n')
        code, out, _ = self.run_cli("show")
        shown = json.loads(out)
        self.assertEqual(shown["files"], [str(path)])
        self.assertEqual(shown["settings"]["merge"], "never")
        self.assertEqual(shown["settings"]["council"]["members"], ["a", "b"])
        self.assertNotIn("issues", shown["settings"])

    def test_repo_file_overrides_key_by_key(self) -> None:
        self.write_user('merge = "never"\n[routes]\ngpt-sol = "codex"\nopus = "claude-subagent"\n')
        self.write_repo('merge = "ask"\n[routes]\ngpt-sol = "t3"\ngem = "gemini"\n[reviewer]\nmodel = "x"\n')
        _, out, _ = self.run_cli("show")
        shown = json.loads(out)
        self.assertEqual(len(shown["files"]), 2)
        settings = shown["settings"]
        self.assertEqual(settings["merge"], "never")
        self.assertEqual(settings["reviewer"], {"model": "x"})
        self.assertEqual(settings["routes"], {"gpt-sol": "t3", "opus": "claude-subagent", "gem": "gemini"})

    def test_repo_file_found_from_subdirectory(self) -> None:
        self.write_repo('merge = "never"\n')
        sub = self.repo / "a" / "b"
        sub.mkdir(parents=True)
        settings, read = config.load(str(sub))
        self.assertEqual(settings["merge"], "never")
        self.assertEqual(len(read), 1)

    def test_outside_a_repo_only_user_file(self) -> None:
        self.write_user('merge = "never"\n')
        elsewhere = self.root / "plain"
        elsewhere.mkdir()
        with mock.patch.object(config, "repo_file", return_value=None):
            settings, read = config.load(str(elsewhere))
        self.assertEqual(settings["merge"], "never")
        self.assertEqual(len(read), 1)

    def test_get_scalar_and_table(self) -> None:
        self.write_user('merge = "never"\n[reviewer]\nmodel = "claude-opus"\n')
        self.assertEqual(json.loads(self.run_cli("get", "merge")[1]), "never")
        self.assertEqual(json.loads(self.run_cli("get", "reviewer")[1]), {"model": "claude-opus"})

    def test_unknown_key_is_ignored_with_a_warning(self) -> None:
        self.write_user('colour = "red"\nmerge = "never"\n')
        code, _, err = self.run_cli("get", "merge")
        self.assertEqual(code, 0)
        self.assertIn("colour", err)


@needs_toml
class RepoFileIsUntrusted(ConfigCase):
    def test_repo_file_cannot_set_gitlab_roots(self) -> None:
        self.write_repo('[gitlab]\nroots = ["github.com"]\n')
        code, out, err = self.run_cli("get", "gitlab")
        self.assertEqual((code, json.loads(out)), (0, {"roots": []}))
        self.assertIn("'gitlab' ignored", err)

    def test_user_roots_stand_when_the_repo_file_sets_some(self) -> None:
        self.write_user('[gitlab]\nroots = ["example.com/gitlab"]\n')
        self.write_repo('[gitlab]\nroots = ["gitlab.com/acme"]\n')
        self.assertEqual(json.loads(self.run_cli("get", "gitlab.roots")[1]), ["example.com/gitlab"])

    def test_forge_ignores_repo_roots(self) -> None:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        import forge
        subprocess.run(["git", "-C", str(self.repo), "remote", "add", "origin", "https://gitlab.com/acme/team/widgets"], check=True)
        self.write_repo('[gitlab]\nroots = ["gitlab.com/acme"]\n')
        with contextlib.redirect_stderr(io.StringIO()):
            roots = forge.gitlab_roots(self.repo, {})
        self.assertEqual(roots, [])
        self.assertEqual(forge.split_remote("https://gitlab.com/acme/team/widgets", roots), ("gitlab.com", "acme/team/widgets"))


@needs_toml
class MergePolicy(ConfigCase):
    def merge(self) -> tuple[str, str]:
        code, out, err = self.run_cli("get", "merge")
        self.assertEqual(code, 0)
        return json.loads(out), err

    def test_removed_value_is_invalid(self) -> None:
        self.write_repo('merge = "when-gate-passes"\n')
        code, out, err = self.run_cli("get", "merge")
        self.assertEqual(code, 2)
        self.assertIn("merge", err)
        self.write_user('merge = "when-gate-passes"\n')
        self.assertEqual(self.run_cli("get", "merge")[0], 2)

    def test_repo_never_alone(self) -> None:
        self.write_repo('merge = "never"\n')
        self.assertEqual(self.merge()[0], "never")

    def test_repo_ask_cannot_loosen_user_never(self) -> None:
        self.write_user('merge = "never"\n')
        self.write_repo('merge = "ask"\n')
        self.assertEqual(self.merge()[0], "never")

    def test_unknown_key_in_known_table_warns(self) -> None:
        path = self.write_user('[reviewer]\nmodle = "x"\n')
        _, _, err = self.run_cli("show")
        self.assertIn("reviewer.modle", err)
        self.assertIn(path.name, err)

    def test_removed_keys_warn(self) -> None:
        self.write_user('force_push = "x"\nissues = "y"\n')
        _, _, err = self.run_cli("show")
        self.assertIn("force_push", err)
        self.assertIn("issues", err)

    def test_gemini_route_ok_and_local_llm_rejected(self) -> None:
        self.write_user('[routes]\na = "gemini"\n')
        self.assertEqual(self.run_cli("get", "routes.a")[0], 0)
        self.write_user('[routes]\na = "local-llm"\n')
        self.assertEqual(self.run_cli("get", "routes.a")[0], 2)


@needs_toml
class Validation(ConfigCase):
    def assert_rejected(self, text: str, key: str, repo: bool = False) -> None:
        path = self.write_repo(text) if repo else self.write_user(text)
        code, out, err = self.run_cli("get", "merge")
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn(path.name, err)  # git may report the temp dir under another spelling
        self.assertIn(key, err)

    def test_bad_merge(self) -> None:
        self.assert_rejected('merge = "always"\n', "merge")

    def test_bad_route(self) -> None:
        self.assert_rejected('[routes]\ngpt-sol = "pigeon"\n', "routes.gpt-sol")

    def test_bad_route_in_repo_file(self) -> None:
        self.assert_rejected('[routes]\ngpt-sol = "pigeon"\n', "routes.gpt-sol", repo=True)

    def test_bad_members(self) -> None:
        self.assert_rejected('[council]\nmembers = "a"\n', "council.members")
        self.assert_rejected('[council]\nmembers = []\n', "council.members")

    def test_gitlab_roots(self) -> None:
        self.assertEqual(self.run_cli("get", "gitlab.roots")[1].strip(), "[]")
        self.write_user('[gitlab]\nroots = ["example.com/gitlab", "example.org:8443/apps/gitlab", "gitlab.example.com"]\n')
        code, out, _ = self.run_cli("get", "gitlab.roots")
        self.assertEqual((code, json.loads(out)[0]), (0, "example.com/gitlab"))
        for bad in ('"example.com/gitlab"', '["https://example.com/gitlab"]', '["example.com/git lab"]', "[1]"):
            self.assert_rejected(f"[gitlab]\nroots = {bad}\n", "gitlab.roots")
        self.assert_rejected('gitlab = "x"\n', "gitlab")

    def test_unsafe_model_names(self) -> None:
        for bad in ("$(id)", 'a"b;c', "a b", "`id`", "a|b"):
            lit = json.dumps(bad)
            self.assert_rejected(f"[council]\nmembers = [{lit}]\n", "council.members", repo=True)
            self.assert_rejected(f"[reviewer]\nmodel = {lit}\n", "reviewer.model", repo=True)
            self.assert_rejected(f"[routes]\n{lit} = \"codex\"\n", "routes.", repo=True)

    def test_normal_model_names_ok(self) -> None:
        self.write_user('[council]\nmembers = ["gpt-5.1", "vendor/model:7b@x+y_z"]\n')
        self.assertEqual(self.run_cli("get", "council.members")[0], 0)

    def test_table_where_text_expected(self) -> None:
        self.assert_rejected('[merge]\nx = 1\n', "merge")

    def test_bad_toml(self) -> None:
        path = self.write_user("merge = \n")
        code, _, err = self.run_cli("show")
        self.assertEqual(code, 2)
        self.assertIn(str(path), err)


class OldPython(ConfigCase):
    def test_file_skipped_with_warning_when_tomllib_missing(self) -> None:
        self.write_user('merge = "never"\n')
        with mock.patch.object(config, "tomllib", None):
            code, out, err = self.run_cli("show")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["settings"]["merge"], "never")
        self.assertEqual(len(err.strip().splitlines()), 1)
        self.assertIn("3.11", err)

    def test_both_files_one_warning_and_merge_never(self) -> None:
        self.write_user('merge = "ask"\n')
        self.write_repo('merge = "ask"\n')
        with mock.patch.object(config, "tomllib", None):
            code, out, err = self.run_cli("get", "merge")
        self.assertEqual(json.loads(out), "never")
        self.assertEqual(len(err.strip().splitlines()), 1)

    def test_no_file_is_silent_when_tomllib_missing(self) -> None:
        with mock.patch.object(config, "tomllib", None):
            code, _, err = self.run_cli("show")
        self.assertEqual((code, err), (0, ""))


if __name__ == "__main__":
    unittest.main()
