"""Tests for pr-wait.py. Every scenario in scenarios.json runs against the GitHub and
GitLab renderings in world.py. GitHub output must equal golden.json, which holds
the output of the original GitHub-only pr-wait. GitLab output must equal it after
neutral() removes URLs and the forge's name."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent / "scripts"
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / "_lib"))

import forge  # noqa: E402
import runner  # noqa: E402

spec = importlib.util.spec_from_file_location("pr_wait", SCRIPTS / "pr-wait.py")
pr_wait = importlib.util.module_from_spec(spec)
sys.modules["pr_wait"] = pr_wait
spec.loader.exec_module(pr_wait)  # type: ignore[union-attr]

GOLDEN = json.loads((HERE / "golden.json").read_text(encoding="utf-8"))
SCENARIOS = runner.load()


@contextlib.contextmanager
def state_home():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as home:
        env = {"XDG_STATE_HOME": home, "LOCALAPPDATA": home}
        with mock.patch.dict(os.environ, env):
            yield Path(home)


def play(scenario: dict, kind: str) -> list[dict]:
    with state_home():
        return runner.run_scenario(pr_wait.main, [pr_wait, forge], scenario, kind)


class ScenarioTests(unittest.TestCase):
    def test_every_scenario_has_a_golden_record(self) -> None:
        self.assertEqual({s["name"] for s in SCENARIOS}, set(GOLDEN))

    def test_github_matches_the_original_script(self) -> None:
        for scenario in SCENARIOS:
            with self.subTest(scenario=scenario["name"]):
                self.assertEqual(play(scenario, "github"), GOLDEN[scenario["name"]])

    def test_gitlab_matches_the_original_script_apart_from_the_forge(self) -> None:
        for scenario in SCENARIOS:
            if scenario.get("forges") == ["github"]:
                continue
            with self.subTest(scenario=scenario["name"]):
                got = play(scenario, "gitlab")
                want = GOLDEN[scenario["name"]]
                self.assertEqual(len(got), len(want))
                for have, expected in zip(got, want):
                    self.assertEqual(have["code"], expected["code"])
                    self.assertEqual(
                        [runner.neutral(line) for line in have["stdout"]],
                        [runner.neutral(line) for line in expected["stdout"]],
                    )


class StateTests(unittest.TestCase):
    def test_state_dir_windows(self) -> None:
        home = Path("home")
        self.assertEqual(
            pr_wait.state_dir({"LOCALAPPDATA": "local", "XDG_STATE_HOME": "/xdg"}, True, home),
            Path("local") / "pr-wait",
        )
        self.assertEqual(pr_wait.state_dir({}, True, home), home / "AppData" / "Local" / "pr-wait")

    def test_state_dir_unix(self) -> None:
        home = Path("home")
        self.assertEqual(pr_wait.state_dir({"XDG_STATE_HOME": "/xdg"}, False, home), Path("/xdg") / "pr-wait")
        self.assertEqual(pr_wait.state_dir({}, False, home), home / ".local" / "state" / "pr-wait")
        # XDG says a relative path is invalid
        self.assertEqual(pr_wait.state_dir({"XDG_STATE_HOME": "state"}, False, home), home / ".local" / "state" / "pr-wait")
        self.assertEqual(pr_wait.state_dir({"XDG_STATE_HOME": ""}, False, home), home / ".local" / "state" / "pr-wait")

    def test_state_key(self) -> None:
        github = forge.GitHub(forge.Repo("github", "github.com", "acme/widgets"))
        ghe = forge.GitHub(forge.Repo("github", "ghe.example.com", "acme/widgets"))
        gitlab = forge.GitLab(forge.Repo("gitlab", "gitlab.example.com:8443", "acme/team/widgets"))
        self.assertEqual(pr_wait.state_key(github, 7), "acme__widgets__7")
        self.assertEqual(pr_wait.state_key(ghe, 7), "ghe.example.com__acme__widgets__7")
        self.assertEqual(pr_wait.state_key(gitlab, 7), "gitlab.example.com_8443__acme__team__widgets__7")

    def watcher(self, directory: Path) -> "pr_wait.Watcher":
        client = forge.GitHub(forge.Repo("github", "github.com", "acme/widgets"))
        return pr_wait.Watcher(client, 7, "ready", 20, directory)

    def test_old_state_gives_a_fresh_baseline(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as root:
            directory = Path(root)
            first = self.watcher(directory)
            self.assertTrue(first.baseline)
            first.reported.add("c:1")
            first.save()
            self.assertFalse(self.watcher(directory).baseline)
            self.assertEqual(self.watcher(directory).reported, {"c:1"})
            old = time.time() - pr_wait.STALE_STATE_SECONDS - 60
            os.utime(first.path, (old, old))
            again = self.watcher(directory)
            self.assertTrue(again.baseline)
            self.assertEqual(again.reported, set())

    def test_unreadable_state_gives_a_baseline(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as root:
            first = self.watcher(Path(root))
            first.path.write_text("{not json", encoding="utf-8")
            self.assertTrue(self.watcher(Path(root)).baseline)


class PidTests(unittest.TestCase):
    def test_this_process_is_alive(self) -> None:
        self.assertTrue(pr_wait.pid_alive(os.getpid()))

    def test_a_finished_process_is_dead(self) -> None:
        child = subprocess.Popen([sys.executable, "-c", "pass"])
        child.wait()
        self.assertFalse(pr_wait.pid_alive(child.pid))


HOLDER = """
import importlib.util, sys
from pathlib import Path
sys.path.insert(0, sys.argv[2])
spec = importlib.util.spec_from_file_location("pr_wait", sys.argv[1])
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
held = mod.lock(Path(sys.argv[3]), "acme/widgets#7")
print("locked", flush=True)
sys.stdin.read()
"""


class LockTests(unittest.TestCase):
    def call_lock(self, path: Path) -> tuple[int | None, str]:
        out = io.StringIO()
        code = None
        with contextlib.redirect_stdout(out):
            try:
                pr_wait.lock(path, "acme/widgets#7").close()
            except SystemExit as exit_:
                code = exit_.code
        return code, out.getvalue()

    def test_lock_writes_our_pid(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as root:
            path = Path(root) / "sub" / "x.lock"
            handle = pr_wait.lock(path, "acme/widgets#7")
            self.assertEqual(path.read_text(encoding="utf-8"), str(os.getpid()))
            handle.close()

    def test_another_process_holds_the_lock(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as root:
            path = Path(root) / "x.lock"
            holder = subprocess.Popen(
                [sys.executable, "-c", HOLDER, str(SCRIPTS / "pr-wait.py"), str(HERE.parents[1] / "_lib"), str(path)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
            )
            try:
                self.assertEqual(holder.stdout.readline().strip(), "locked")
                code, out = self.call_lock(path)
                self.assertEqual(code, 2)
                self.assertIn(f"pid {holder.pid} already watches acme/widgets#7", out)
                stop = "taskkill /PID" if sys.platform == "win32" else "kill"
                self.assertIn(f"`{stop} {holder.pid}`", out)
            finally:
                holder.stdin.close()
                holder.wait(timeout=20)
                holder.stdout.close()
            # once the holder exits, the lock is free
            code, _ = self.call_lock(path)
            self.assertIsNone(code)

    def test_stale_lock_is_taken_over(self) -> None:
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as root:
            path = Path(root) / "x.lock"
            path.write_text(str(dead.pid), encoding="utf-8")
            # the lock call fails once although the holder is gone, as on a file system that keeps the lock
            with mock.patch.object(pr_wait, "try_lock", side_effect=[False, True]) as attempts:
                handle = pr_wait.lock(path, "acme/widgets#7")
            self.assertEqual(attempts.call_count, 2)
            self.assertEqual(path.read_text(encoding="utf-8"), str(os.getpid()))
            handle.close()

    def test_a_live_pid_is_not_stale(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as root:
            path = Path(root) / "x.lock"
            path.write_text(str(os.getpid()), encoding="utf-8")
            with mock.patch.object(pr_wait, "try_lock", return_value=False):
                code, out = self.call_lock(path)
            self.assertEqual(code, 2)
            self.assertIn(f"pid {os.getpid()} already watches", out)
            self.assertEqual(path.read_text(encoding="utf-8"), str(os.getpid()))

    def test_an_unknown_holder_is_not_stale(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as root:
            path = Path(root) / "x.lock"
            path.write_text("", encoding="utf-8")
            with mock.patch.object(pr_wait, "try_lock", return_value=False):
                code, out = self.call_lock(path)
            self.assertEqual(code, 2)
            self.assertIn("pid unknown already watches", out)


class ShimTests(unittest.TestCase):
    def test_shim_runs_the_script_and_passes_the_exit_code(self) -> None:
        proc = subprocess.run([sys.executable, str(SCRIPTS / "pr-wait")], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("pr-wait: missing PR number", proc.stdout)

    def test_help_names_the_forge_flag(self) -> None:
        proc = subprocess.run([sys.executable, str(SCRIPTS / "pr-wait.py"), "--help"], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0)
        self.assertIn("--forge", proc.stdout)


if __name__ == "__main__":
    unittest.main()
