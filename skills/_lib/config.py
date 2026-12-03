#!/usr/bin/env python3
"""config: read the tstack settings file.

  config.py get KEY      print one value as JSON (dotted key, e.g. council.members)
  config.py show         print the merged settings and the files that were read

Both take [--path DIR], the checkout whose .tstack.toml applies (default: .).

Files, later ones override earlier ones key by key (tables merge one level deep):
  1. $XDG_CONFIG_HOME/tstack/config.toml, or ~/.config/tstack/config.toml
     (Windows: %APPDATA%\\tstack\\config.toml)
  2. .tstack.toml at the root of the repo that --path is in

Keys (a missing key means the default, which is upstream's behavior):
  merge        never | ask     default ask
  [council]    members = [model, ...]
  [reviewer]   model = model
  [routes]     model = t3 | codex | claude-subagent | gemini
  [gitlab]     roots = ["example.com/gitlab", ...]  GitLab served under a path

The repo file can only make "merge" stricter (never < ask): the stricter of the
user and repo values wins, so a repo "ask" never undoes a user "never". It cannot
set [gitlab]: that is ignored with a warning, as roots change how URLs are read.
On 3.10 (no tomllib) with any config file present, merge is "never".

A bad value prints a message that names the file and the key, and exits 2.
Reading TOML needs Python 3.11+ (tomllib); see above for 3.10. Stdlib only.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Sequence

try:
    import tomllib
except ImportError:  # Python 3.10
    tomllib = None  # type: ignore[assignment]

DEFAULTS: dict[str, Any] = {
    "merge": "ask",
    "council": {"members": ["claude-opus", "gpt-sol", "gemini-pro"]},
    "reviewer": {"model": "gpt-sol"},
    "routes": {},
    "gitlab": {"roots": []},
}
MERGE = ("never", "ask")
MODEL_NAME = re.compile(r"[A-Za-z0-9._:/@+-]+")
ROUTES = ("t3", "codex", "claude-subagent", "gemini")
TABLE_KEYS = {"council": ("members",), "reviewer": ("model",), "gitlab": ("roots",)}
ROOT = re.compile(r"[A-Za-z0-9.-]+(?::\d+)?(?:/[\w.-]+)*")


class ConfigError(Exception):
    pass


def user_file() -> Path:
    if os.name == "nt":
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "tstack" / "config.toml"


def repo_file(path: str) -> Path | None:
    try:
        top = subprocess.run(
            ["git", "-C", path, "rev-parse", "--show-toplevel"],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None
    return Path(top) / ".tstack.toml" if top else None


def is_text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def is_model(value: Any) -> bool:
    # Model names end up in shell commands, and a repo file is untrusted.
    return isinstance(value, str) and MODEL_NAME.fullmatch(value) is not None


def validate(data: dict[str, Any], source: Path) -> None:
    def bad(key: str, why: str) -> ConfigError:
        return ConfigError(f"{source}: {key}: {why}")

    def unknown_in(table: str, value: dict[str, Any]) -> None:
        for sub in value:
            if sub not in TABLE_KEYS[table]:
                print(f"config: {source}: unknown key '{table}.{sub}' ignored", file=sys.stderr)

    for key, value in data.items():
        if key == "merge":
            if value not in MERGE:
                raise bad(key, f"{value!r} is not one of {', '.join(MERGE)}")
        elif key == "council":
            if not isinstance(value, dict):
                raise bad(key, "must be a table")
            unknown_in(key, value)
            members = value.get("members", [])
            if not isinstance(members, list) or not members or not all(is_text(m) for m in members):
                raise bad("council.members", "must be a non-empty list of model names")
            if not all(is_model(m) for m in members):
                raise bad("council.members", "model names may only use letters, digits and ._:/@+-")
        elif key == "reviewer":
            if not isinstance(value, dict):
                raise bad(key, "must be a table")
            unknown_in(key, value)
            if "model" in value and not is_text(value["model"]):
                raise bad("reviewer.model", "must be a non-empty string")
            if "model" in value and not is_model(value["model"]):
                raise bad("reviewer.model", "model names may only use letters, digits and ._:/@+-")
        elif key == "gitlab":
            if not isinstance(value, dict):
                raise bad(key, "must be a table")
            unknown_in(key, value)
            roots = value.get("roots", [])
            if not isinstance(roots, list) or not all(isinstance(r, str) and ROOT.fullmatch(r) for r in roots):
                raise bad("gitlab.roots", "must be a list of HOST or HOST/PATH, such as example.com/gitlab (no scheme)")
        elif key == "routes":
            if not isinstance(value, dict):
                raise bad(key, "must be a table")
            for model, route in value.items():
                if not is_model(model):
                    raise bad(f"routes.{model}", "model names may only use letters, digits and ._:/@+-")
                if route not in ROUTES:
                    raise bad(f"routes.{model}", f"{route!r} is not one of {', '.join(ROUTES)}")
        else:
            print(f"config: {source}: unknown key {key!r} ignored", file=sys.stderr)


def merge_into(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    out = {k: (dict(v) if isinstance(v, dict) else v) for k, v in base.items()}
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key].update(value)
        else:
            out[key] = value
    return out


def load(path: str = ".") -> tuple[dict[str, Any], list[str]]:
    """Return (merged settings, files read). Raises ConfigError on a bad file.

    The repo file may only make merge stricter than the user file."""
    merged = merge_into(DEFAULTS, {})
    read: list[str] = []
    user = user_file()
    repo = repo_file(path)
    present = [f for f in (user, repo) if f is not None and f.is_file()]
    if present and tomllib is None:
        print(f"config: {', '.join(str(f) for f in present)} not read, reading TOML needs "
              "Python 3.11+; merge fails closed to 'never', other settings use defaults",
              file=sys.stderr)
        merged["merge"] = "never"
        return merged, read
    for file in present:
        try:
            with open(file, "rb") as handle:
                data = tomllib.load(handle)
        except tomllib.TOMLDecodeError as error:
            raise ConfigError(f"{file}: {error}") from None
        except OSError as error:
            raise ConfigError(f"{file}: {error.strerror or error}") from None
        if file == repo and "gitlab" in data:
            # Roots change how remote URLs are read, so only the user may set them.
            print(f"config: {file}: 'gitlab' ignored, set it in {user} or $GITLAB_HOST", file=sys.stderr)
            data = {k: v for k, v in data.items() if k != "gitlab"}
        validate(data, file)
        if file == repo and "merge" in data:
            data = dict(data)
            asked = data.pop("merge")
            if MERGE.index(asked) < MERGE.index(merged["merge"]):
                merged["merge"] = asked
        merged = merge_into(merged, data)
        read.append(str(file))
    return merged, read


def lookup(settings: dict[str, Any], key: str) -> Any:
    value: Any = settings
    for part in key.split("."):
        if not isinstance(value, dict) or part not in value:
            raise KeyError(key)
        value = value[part]
    return value


def main(argv: Sequence[str] | None = None) -> int:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--path", default=".", help="checkout whose .tstack.toml applies (default: .)")
    parser = argparse.ArgumentParser(prog="config.py", description="Read the tstack settings.")
    sub = parser.add_subparsers(dest="command", required=True)
    get = sub.add_parser("get", parents=[common], help="print one value as JSON")
    get.add_argument("key", help="dotted key, e.g. merge or council.members")
    sub.add_parser("show", parents=[common], help="print the merged settings and the files read")
    args = parser.parse_args(argv)
    try:
        settings, read = load(args.path)
    except ConfigError as error:
        print(f"config: {error}", file=sys.stderr)
        return 2
    if args.command == "show":
        print(json.dumps({"settings": settings, "files": read}, indent=2))
        return 0
    try:
        print(json.dumps(lookup(settings, args.key)))
    except KeyError:
        print(f"config: no such key: {args.key}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
