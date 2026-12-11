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
"""Applies a plan to GitHub. The only module that writes.

The set of actions is closed: add/remove the skill's own labels, post one templated comment, submit one
"request changes" review, dismiss the tool's own earlier review, close. Each is gated by config (`enforce`) and
nothing is written without --apply.
"""

from __future__ import annotations

from urllib.parse import quote

from . import github as gh


def describe(plan: dict) -> list[str]:
    """What applying the plan would do, one line per action."""
    out = []
    if plan["skip"]:
        return out
    if plan["review"]:
        out.append("submit a REQUEST_CHANGES review")
    if plan["comment"]:
        out.append("post a comment")
    if plan["close"]:
        out.append("close")
    if plan["labels_remove"]:
        out.append("remove labels: " + ", ".join(plan["labels_remove"]))
    if plan["labels_add"]:
        out.append("add labels: " + ", ".join(plan["labels_add"]))
    if plan["dismiss_reviews"]:
        out.append("dismiss the tool's earlier blocking review")
    return out


def stale(repo: str, plan: dict) -> str | None:
    """Why the plan no longer fits the item, or None. Read-only.

    The plan was made from one reading of the item. Anything that happened since (a push, an edited description,
    a new comment that may be the agreement the plan missed, a label, a conversion to draft) drops the plan: the
    item is still untriaged or still selected, so the next run decides again from the new state.
    """
    n = plan["number"]
    current = gh.rest("GET", f"repos/{repo}/{'pulls' if plan['kind'] == 'pr' else 'issues'}/{n}")
    if current["state"] != "open":
        return "no longer open"
    if plan["kind"] == "pr":
        if current["head"]["sha"] != plan["head_sha"]:
            return "the head moved since the plan was made"
        if current.get("draft"):
            return "converted to draft since the plan was made"
    if plan.get("updated_at") and current["updated_at"] != plan["updated_at"]:
        return "changed since the plan was made"
    # An ownership decision also rests on the issue: it may have been assigned, unticked or answered meanwhile.
    for basis in plan.get("ownership_basis") or []:
        issue = gh.rest("GET", f"repos/{repo}/issues/{basis['issue']}")
        if basis.get("updated_at") and issue["updated_at"] != basis["updated_at"]:
            return f"issue #{basis['issue']} changed since the plan was made"
    return None


def apply(repo: str, plan: dict, cfg: dict) -> list[str]:
    """Carry out the plan. Returns what was done; raises when a write fails.

    The order keeps a failure half-way from leaving a wrong public state: the comment first (its marker stops a
    repeat), then the close, and the labels last. A run that fails before the labels leaves the item without its
    new state label, so the next run picks it up again.
    """
    if plan["skip"]:
        return []
    why = stale(repo, plan)
    if why:
        return [f"skipped: {why}"]
    n, enforce, done = plan["number"], cfg["enforce"], []
    allowed = set(cfg["labels"].values())
    if enforce["comment"] and plan["review"] and enforce["request_changes"]:
        gh.rest("POST", f"repos/{repo}/pulls/{n}/reviews",
                {"event": "REQUEST_CHANGES", "body": plan["review"]["body"], "commit_id": plan["head_sha"]})
        done.append("requested changes")
    elif enforce["comment"] and (plan["comment"] or plan["review"]):
        gh.rest("POST", f"repos/{repo}/issues/{n}/comments", {"body": plan["comment"] or plan["review"]["body"]})
        done.append("commented")
    if plan["close"] and enforce["close"]:
        gh.rest("PATCH", f"repos/{repo}/issues/{n}", {"state": "closed", "state_reason": "not_planned"})
        done.append("closed")
    # Before the labels: once the state label is there the item is not selected again, and a review that could
    # not be dismissed would stay.
    for review_id in plan["dismiss_reviews"]:
        gh.rest("PUT", f"repos/{repo}/pulls/{n}/reviews/{review_id}/dismissals",
                {"message": "The reason for this automated review no longer applies.", "event": "DISMISS"})
        done.append("dismissed the tool's earlier blocking review")
    if enforce["label"]:
        remove = [x for x in plan["labels_remove"] if x in allowed]
        add = [x for x in plan["labels_add"] if x in allowed]
        waiting = cfg["labels"]["waiting"]
        if plan["refresh_waiting"]:
            remove, add = remove + [waiting], add + [waiting]
        for name in remove:
            try:
                gh.rest("DELETE", f"repos/{repo}/issues/{n}/labels/{quote(name, safe='')}")
                done.append(f"removed {name}")
            except gh.GitHubError as e:
                if e.status != 404:
                    raise
        if add:
            gh.rest("POST", f"repos/{repo}/issues/{n}/labels", {"labels": add})
            done.append("added " + ", ".join(add))
    return done


def ensure_labels(repo: str, cfg: dict, write: bool) -> list[str]:
    """Create the skill's labels that the repository does not have yet."""
    existing = {x["name"] for x in gh.rest_all(f"repos/{repo}/labels", 1000)}
    out = []
    for key, (color, description) in cfg["label_info"].items():
        name = cfg["labels"][key]
        if name in existing:
            continue
        if write:
            gh.rest("POST", f"repos/{repo}/labels", {"name": name, "color": color, "description": description})
        out.append(name)
    return out
