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
        self.assertEqual(shown["settings"]["issues"], "fixes-trailer")

    def test_repo_file_overrides_key_by_key(self) -> None:
        self.write_user('merge = "never"\nissues = "closes-trailer"\n[routes]\ngpt-sol = "codex"\nopus = "claude-subagent"\n')
        self.write_repo('merge = "when-gate-passes"\n[routes]\ngpt-sol = "t3"\n')
        _, out, _ = self.run_cli("show")
        shown = json.loads(out)
        self.assertEqual(len(shown["files"]), 2)
        settings = shown["settings"]
        self.assertEqual(settings["merge"], "when-gate-passes")
        self.assertEqual(settings["issues"], "closes-trailer")
        self.assertEqual(settings["routes"], {"gpt-sol": "t3", "opus": "claude-subagent"})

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
        self.assert_rejected('[routes]\ngpt-sol = "local-llm"\n', "routes.gpt-sol")

    def test_bad_route_in_repo_file(self) -> None:
        self.assert_rejected('[routes]\ngpt-sol = "pigeon"\n', "routes.gpt-sol", repo=True)

    def test_bad_members(self) -> None:
        self.assert_rejected('[council]\nmembers = "a"\n', "council.members")
        self.assert_rejected('[council]\nmembers = []\n', "council.members")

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
        self.assertEqual(json.loads(out)["settings"]["merge"], "ask")
        self.assertEqual(len(err.strip().splitlines()), 1)
        self.assertIn("3.11", err)

    def test_no_file_is_silent_when_tomllib_missing(self) -> None:
        with mock.patch.object(config, "tomllib", None):
            code, _, err = self.run_cli("show")
        self.assertEqual((code, err), (0, ""))


if __name__ == "__main__":
    unittest.main()
