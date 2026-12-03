"""Test doubles for the gh, glab and git calls that forge.py makes. No network."""

from __future__ import annotations

import json
import subprocess
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator
from unittest import mock

FIXTURES = Path(__file__).parent / "fixtures"


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def fixture_json(name: str) -> Any:
    return json.loads(fixture(name))


def reply(stdout: str = "", stderr: str = "", code: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], code, stdout, stderr)


def normalize(argv: list[str]) -> list[str]:
    """argv without `--hostname HOST`, so one handler serves github.com and a self-hosted host."""
    out, skip = [], False
    for part in argv:
        if skip:
            skip = False
        elif part == "--hostname":
            skip = True
        else:
            out.append(part)
    return out


Handler = Callable[[list[str], str | None], subprocess.CompletedProcess[str]]


class Cli:
    """Stands in for subprocess.run. Handlers are tried in order. A handler is a
    prefix of the argv (as a tuple, matched after `--hostname` is dropped) or a
    function, and answers with a reply or a function that builds one. The calls
    are recorded in `calls`."""

    def __init__(self) -> None:
        self.handlers: list[tuple[Any, Any]] = []
        self.calls: list[list[str]] = []
        self.inputs: list[str | None] = []  # stdin as text
        self.raw_inputs: list[bytes | str | None] = []  # stdin as given to the child
        self.cwds: list[Any] = []
        self.hostnames: list[str] = []  # the value of each `--hostname`, in order

    def on(self, match: tuple[str, ...] | Callable[[list[str]], bool], answer: Any) -> Cli:
        self.handlers.append((match, answer))
        return self

    def __call__(self, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        argv = [str(a) for a in argv]
        self.hostnames += [argv[i + 1] for i, part in enumerate(argv[:-1]) if part == "--hostname"]
        argv = normalize(argv)
        self.calls.append(argv)
        given = kwargs.get("input")
        self.raw_inputs.append(given)
        self.inputs.append(given.decode("utf-8") if isinstance(given, bytes) else given)
        self.cwds.append(kwargs.get("cwd"))
        for match, answer in self.handlers:
            hit = match(argv) if callable(match) else tuple(argv[: len(match)]) == match
            if hit:
                return answer(argv, self.inputs[-1]) if callable(answer) else answer
        return reply(stderr=f"fake: no handler for {' '.join(argv)}", code=1)

    def count(self, *prefix: str) -> int:
        return sum(1 for call in self.calls if tuple(call[: len(prefix)]) == prefix)


@contextmanager
def installed(cli: Cli, *modules: Any) -> Iterator[Cli]:
    """Route subprocess.run and time.sleep in the given modules to the fake and a no-op."""
    with mock.patch("subprocess.run", cli):
        patches = [mock.patch.object(m.time, "sleep", lambda _s: None) for m in modules]
        for p in patches:
            p.start()
        try:
            yield cli
        finally:
            for p in patches:
                p.stop()
