"""Run pr-wait.py as a real __main__ process against the fake gh. test_pr_wait.py
starts this with stdout as a pipe to check encoding. argv[1] is a scenario run as
JSON: the "args" for pr-wait and the "polls" for world.py."""

from __future__ import annotations

import json
import runpy
import sys
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / "_lib" / "tests"))

from world import make_cli  # noqa: E402

data = json.loads(sys.argv[1])
cli, _world = make_cli(data, "github")
sys.argv = ["pr-wait", *data["args"]]
with mock.patch("subprocess.run", cli), mock.patch("time.sleep", lambda _s: None):
    runpy.run_path(str(HERE.parent / "scripts" / "pr-wait.py"), run_name="__main__")
