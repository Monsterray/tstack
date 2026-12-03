"""Run a pr-wait `main()` in-process against a scenario from scenarios.json."""

from __future__ import annotations

import contextlib
import gc
import io
import json
import re
import sys
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "_lib" / "tests"))

import fakes  # noqa: E402
from world import make_cli  # noqa: E402

SCENARIOS = Path(__file__).with_name("scenarios.json")


def load() -> list[dict[str, Any]]:
    return json.loads(SCENARIOS.read_text(encoding="utf-8"))


def run_once(main: Callable[[], None], modules: list[Any], data: dict[str, Any], forge: str, argv: list[str]) -> tuple[list[str], int]:
    """Run main() with the given arguments. Returns the stdout lines and the exit code."""
    cli, _world = make_cli(data, forge)
    out = io.StringIO()
    code: Any = 0
    with fakes.installed(cli, *modules), mock_argv(["pr-wait", *argv]):
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            try:
                main()
            except SystemExit as exit_:
                code = exit_.code
    gc.collect()  # drop the lock handle of this run before the next run starts
    return out.getvalue().splitlines(), 0 if code is None else code


@contextlib.contextmanager
def mock_argv(argv: list[str]):
    saved = sys.argv
    sys.argv = argv
    try:
        yield
    finally:
        sys.argv = saved


def run_scenario(main: Callable[[], None], modules: list[Any], scenario: dict[str, Any], forge: str) -> list[dict[str, Any]]:
    """Every run of a scenario, in order. Runs share the state directory."""
    results = []
    for run in scenario["runs"]:
        data = {**{k: v for k, v in scenario.items() if k != "runs"}, **run}
        lines, code = run_once(main, modules, data, forge, run["args"])
        results.append({"stdout": lines, "code": code})
    return results


def neutral(line: str) -> str:
    """A line without what differs between forges: URLs and the forge's name."""
    line = re.sub(r"https?://\S+", "<url>", line)
    return line.replace("GitHub", "<forge>").replace("GitLab", "<forge>")
