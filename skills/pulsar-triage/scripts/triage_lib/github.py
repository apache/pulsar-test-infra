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
"""Minimal GitHub client on urllib.

The token (GH_TOKEN / GITHUB_TOKEN, or `gh auth token` for local runs) stays in this process: it is never given
to the model, never placed in a tool result, and removed from the environment of the agent subprocess.
"""

from __future__ import annotations

import json
import os
import subprocess
import urllib.error
import urllib.request

API = "https://api.github.com"
_token: str | None = None


class GitHubError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(f"GitHub {status}: {message}")
        self.status = status


def token() -> str:
    global _token
    if _token is None:
        _token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""
        if not _token:
            try:
                _token = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, check=True).stdout.strip()
            except (OSError, subprocess.CalledProcessError):
                _token = ""
    return _token


def _request(method: str, url: str, body=None, accept: str | None = None) -> str:
    headers = {
        "User-Agent": "pulsar-triage",
        "Accept": accept or "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token():
        headers["Authorization"] = f"Bearer {token()}"
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=60) as res:
            return res.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raise GitHubError(e.code, e.read().decode("utf-8", "replace")[:300]) from None


def rest(method: str, path: str, body=None, accept: str | None = None, raw: bool = False):
    url = path if path.startswith("http") else f"{API}/{path.lstrip('/')}"
    text = _request(method, url, body, accept)
    if raw:
        return text
    return json.loads(text) if text else None


def rest_all(path: str, limit: int = 300) -> list:
    """GET every page of a list endpoint, up to `limit` entries."""
    out: list = []
    page = 1
    while len(out) < limit:
        items = rest("GET", f"{path}{'&' if '?' in path else '?'}per_page=100&page={page}")
        if not isinstance(items, list):
            break
        out.extend(items)
        if len(items) < 100:
            break
        page += 1
    return out[:limit]


def graphql(query: str, variables: dict | None = None, tolerate: tuple[str, ...] = ()) -> dict:
    """Run a query. Any error fails the call, so that a partial answer is never mistaken for a complete one.

    `tolerate` names fields whose errors are accepted (the field is then null in the result), for data that a
    token may lack permission for and that the caller treats as optional.
    """
    res = json.loads(_request("POST", f"{API}/graphql", {"query": query, "variables": variables or {}}))
    errors = [e for e in res.get("errors") or [] if not (e.get("path") and e["path"][-1] in tolerate)]
    if errors or not res.get("data"):
        raise GitHubError(200, json.dumps(errors or res)[:400])
    return res["data"]
