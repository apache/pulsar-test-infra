#!/usr/bin/env -S uv run
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.
"""The triage run of the reusable workflow .github/workflows/triage.yaml.

Reads its inputs from the environment: APPLY (true|false), ONLY_PR, ONLY_ISSUE, LIMIT, USE_LLM (true|false),
LLMAO_KEY. An input that is not what it should be fails the run: a mistyped pull request number must never
widen an apply run from one item to the whole queue.

Needs only the standard library, so the workflow starts it with `python3`. It starts triage.py through uv
when the judge is used, because the judge needs the Claude Agent SDK that uv installs from the pinned
requirement in triage.py.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

TRIAGE = Path(__file__).resolve().parent / "triage.py"


def fail(message: str):
    print(f"::error::{message}", file=sys.stderr)
    sys.exit(2)


def number(name: str, value: str) -> str:
    if not re.fullmatch(r"[1-9][0-9]{0,8}", value):
        fail(f"{name} must be a number, got '{value}'")
    return value


def boolean(name: str, value: str, default: bool) -> bool:
    if value == "":
        return default
    if value not in ("true", "false"):
        fail(f"{name} must be true or false")
    return value == "true"


# This process holds the token that writes labels and comments: what it installs is pinned.
UV_VERSION = "0.13.14"


def command(env: dict) -> list[str]:
    """The command line for triage.py, without the interpreter."""
    args = ["run", "--limit", number("limit", env.get("LIMIT") or "10")]
    if env.get("ONLY_PR"):
        args += ["--pr", number("pr", env["ONLY_PR"])]
    if env.get("ONLY_ISSUE"):
        args += ["--issue", number("issue", env["ONLY_ISSUE"])]
    if boolean("apply", env.get("APPLY", ""), False):
        args.append("--apply")
    if env.get("TRIAGE_STATE"):
        args += ["--state", env["TRIAGE_STATE"]]
    if boolean("reset-state", env.get("RESET_STATE", ""), False):
        args.append("--reset-state")
    if not (boolean("llm", env.get("USE_LLM", ""), True) and env.get("LLMAO_KEY")):
        # Hard signals only: the standard library is enough, so nothing is installed.
        args.append("--no-llm")
    return args


def main():
    args = command(dict(os.environ))
    if "--no-llm" in args:
        os.execv(sys.executable, [sys.executable, str(TRIAGE), *args])
    if not shutil.which("uv"):
        subprocess.run(["pipx", "install", f"uv=={UV_VERSION}"], check=True)
        os.environ["PATH"] = os.pathsep.join([str(Path.home() / ".local" / "bin"), os.environ.get("PATH", "")])
    # --locked: exactly the versions and hashes of triage.py.lock, which is reviewed like the code.
    os.execvp("uv", ["uv", "run", "--locked", "--script", str(TRIAGE), *args])


if __name__ == "__main__":
    main()
