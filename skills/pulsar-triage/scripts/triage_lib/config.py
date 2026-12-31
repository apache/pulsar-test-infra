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
"""Configuration: defaults, overridden by config.json next to the skill and by TRIAGE_* environment variables."""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent.parent

DEFAULTS: dict = {
    "repo": "apache/pulsar",
    "labels": {
        # State: exactly one of these is set on a triaged item. An open item with none of them is untriaged.
        "passed": "triage/passed",
        "waiting": "triage/waiting-for-author",
        "maintainer": "triage/needs-maintainer",
        # Set by a committer to ask for another round; removed by the bot when it has done it.
        "retriage": "triage/retriage",
        # Flags.
        "accountability": "triage/accountability",
        "restricted": "triage/restricted-files",
        "duplicate": "triage/duplicate-work",
        # Value.
        "from_user": "triage/from-user",
        "priority_high": "triage/priority-high",
        "priority_medium": "triage/priority-medium",
        "priority_low": "triage/priority-low",
        # Existing apache/pulsar label, used for issues that miss required information.
        "need_info": "need-info",
    },
    # name -> [color, description]; used by `triage.py labels`.
    "label_info": {
        # State reads as a traffic light. Shades are picked to differ from existing apache/pulsar labels
        # (need-info fbca04, type/bug and release/blocker d93f0b, type/* 5319e7, ready-to-test 0052cc).
        "passed": ["2da44e", "Triage: the quality gate passed"],  # green: go
        "waiting": ["d4a72c", "Triage: a request was made to the author; re-checked when the author responds"],  # amber: wait
        "maintainer": ["bc4c00", "Triage: a maintainer needs to look at this and decide"],  # deep orange: a person must act
        "retriage": ["54aeff", "Add this label to get the PR or issue triaged again"],  # light blue: a request, not a verdict
        # Flags. Accountability is a neutral slate on purpose: it is a reminder, not an accusation.
        "accountability": ["57606a", "Triage: reminded of the ASF generative tooling policy (a human is accountable)"],
        "restricted": ["cf222e", "Triage: changes CI, .asf.yaml or build files"],  # red: the one flag with a security side
        "duplicate": ["cfd3d7", "Triage: overlaps with other work on the same issue"],  # GitHub's own grey for duplicates
        # Value. Priority is one hue in three strengths, so it reads as a scale and not as a state.
        "from_user": ["0969da", "Triage: the author shows real-world Pulsar usage"],  # blue: positive information
        "priority_high": ["bf3989", "Triage ranking: high"],
        "priority_medium": ["e99bcb", "Triage ranking: medium"],
        "priority_low": ["f6d5e8", "Triage ranking: low"],
    },
    # Staged rollout: what an unattended run may do by itself. An action that is off becomes a proposal:
    # the item gets triage/needs-maintainer and the proposal is listed in the run summary.
    "enforce": {"label": True, "comment": True, "request_changes": False, "close": False},
    "thresholds": {
        # "Contributed to a very high number of public repositories in the last 12 months."
        "repo_spread": 30,
        # "Without public activity": fewer public contributions than this in the last 12 months.
        "min_public_contributions": 5,
        # Authors with at least this many merged PRs in the repository are not subject to the account rules.
        "trusted_merged_prs": 5,
        # ... and for an account over the `repo_spread` line.
        "trusted_merged_prs_spread": 10,
        # An issue author who ticked "I'm willing to submit a PR!" keeps the issue for this long without a PR.
        "issue_author_grace_days": 30,
        # A description without the template's sections is read by the judge when it has at least this much text.
        "description_readable_chars": 200,
        # The Human oversight checkbox is expected this long after it came into the template: a description can be
        # made from an older copy of the template (a fork that is behind, a tool's cache).
        "oversight_checkbox_grace_hours": 24,
        "large_change_lines": 400,
        "large_change_files": 15,
        # Leave fresh items alone for a while (the author may still be editing).
        "min_age_minutes": 60,
        # A reviewer's comment the author has not answered for this long.
        "unanswered_days": 3,
        # With fewer checks than this on the head commit, the project's CI has not run in full (it waits for a
        # maintainer's approval or the ready-to-test label).
        # A fork PR without a CI run is reported only this long after the last push: the run may not have started.
        "fork_ci_grace_hours": 2, "fork_ci_run_retention_days": 60,
        # State between runs: an unchanged item is looked at again after this long, for the rules that depend on the
        # clock. Sooner while it is a day old or its CI is still running.
        "state_recheck_hours": 24, "state_recheck_soon_hours": 3,
        # How long a contributor's history in the repository is reused (nobody's permission is ever stored).
        "state_people_hours": 24,
        # ... and the profile of an account that is over the `repo_spread` line: it stays there for a long time.
        "state_profile_spread_days": 30,
        "ci_full_min_checks": 10,
        # Checks whose failure alone does not mean the change is broken: the flaky-test suite and the roll-up
        # check that fails with it. Matched as case-insensitive substrings of the check name.
        "ci_flaky_checks": ["flaky tests", "checks completed"],
        # The job that stops the CI of a pull request that is not ready for it: a draft, stacked on another one, or
        # without the ready-to-test label and the required reviews. Its failure means that the CI has not run, which
        # is not the author's to fix. Matched in the same way.
        "ci_gate_checks": ["preconditions"],
        # A PR nobody has reviewed for this long ranks higher.
        "first_review_wait_days": 14,
    },
    "llm": {
        # ASF LLM gateway (https://llm.apache.org/help/claude-code). The key comes from LLMAO_KEY.
        "base_url": "https://llm.apache.org",
        "model": "gemma4-26b",
        "max_context_tokens": 120000,
        "max_output_tokens": 8192,
        "max_turns": 12,
        # Extended thinking on the gateway. Off: its models can think for minutes before the first tool call.
        "thinking": False,
        # "dontAsk" denies every tool that is not one of the skill's own. "bypassPermissions" can be chosen with
        # --permission-mode where the default does not work. The agent has no built-in tools either way.
        "permission_mode": "dontAsk",
    },
    # Accounts whose comments carry the triage marker, besides the account that runs the script.
    "bot_logins": ["github-actions"],
    # Where the valid title types and components are read from, on the default branch. Empty: the built-in copy.
    "title_rules_file": ".github/workflows/ci-semantic-pull-request.yml",
    # The pull request template has a "Human oversight" section with a confirmation checkbox, which pull requests
    # opened since then are asked to tick. Since when is found from the history of this file on the default branch
    # (empty: the checkbox is not asked for, unless a time is given below).
    "pr_template_file": ".github/PULL_REQUEST_TEMPLATE.md",
    # A time (ISO 8601, UTC) to use instead of the one found from the history. Empty: found from the history.
    "oversight_checkbox_since": "",
    # Issues opened before the triage was taken into use are not picked up as new (the backlog is left alone). That
    # time is when this workflow file came to the default branch of the repository; empty: no limit.
    "workflow_file": ".github/workflows/triage.yaml",
    # A time (ISO 8601, UTC) to use instead of the one found from the workflow file. Empty: found from the file.
    "issues_since": "",
    "limits": {"text_chars": 6000, "comment_chars": 1500, "comments": 40, "patch_chars": 12000, "files": 300},
}


def _merge(a: dict, b: dict) -> dict:
    out = dict(a)
    for k, v in (b or {}).items():
        out[k] = _merge(a[k], v) if isinstance(v, dict) and isinstance(a.get(k), dict) else v
    return out


def _bool(v: str) -> bool:
    return v.strip().lower() in ("1", "true", "yes", "on")


def load_config(overrides: dict | None = None) -> dict:
    cfg = copy.deepcopy(DEFAULTS)
    path = Path(os.environ.get("TRIAGE_CONFIG") or SKILL_DIR / "config.json")
    if path.exists():
        cfg = _merge(cfg, json.loads(path.read_text()))
    env = os.environ
    if env.get("TRIAGE_REPO"):
        cfg["repo"] = env["TRIAGE_REPO"]
    if env.get("TRIAGE_ENFORCE_CLOSE"):
        cfg["enforce"]["close"] = _bool(env["TRIAGE_ENFORCE_CLOSE"])
    if env.get("TRIAGE_ENFORCE_REQUEST_CHANGES"):
        cfg["enforce"]["request_changes"] = _bool(env["TRIAGE_ENFORCE_REQUEST_CHANGES"])
    if env.get("TRIAGE_MODEL"):
        cfg["llm"]["model"] = env["TRIAGE_MODEL"]
    if env.get("TRIAGE_LLM_BASE_URL"):
        cfg["llm"]["base_url"] = env["TRIAGE_LLM_BASE_URL"]
    return _merge(cfg, overrides or {})
