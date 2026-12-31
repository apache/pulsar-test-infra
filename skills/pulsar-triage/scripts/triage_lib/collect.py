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
"""Reads from GitHub: which items need triage, and everything the rules need to know about one item.

Read-only. Nothing from a PR is checked out, built or run: the diff is read through the API as text.

Whatever cannot be read completely is recorded in the item's `incomplete` list. decide.py then leaves the item
alone instead of deciding on partial data.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from . import github as gh
from . import signals as S

MARKER = "pulsar-triage:v1"
_MARKER_RE = re.compile(rf"<!--\s*{re.escape(MARKER)}\s*(\{{.*?\}})\s*-->", re.S)
# Organization members are not necessarily committers of this repository: used only to decide whose permission
# is worth looking up.
# Who may have write access. A committer whose organization membership is private shows as CONTRIBUTOR to a token
# that is not a member's (the workflow's token), so the permission is looked up for those too.
WRITE_ASSOCIATIONS = ("MEMBER", "OWNER", "COLLABORATOR", "CONTRIBUTOR")
WRITE_PERMISSIONS = ("admin", "write")

_COMMENT = "author{login __typename} authorAssociation body createdAt"
_AUTHOR = """author{ login __typename ... on User { createdAt name company bio followers{totalCount}
    repositories(privacy:PUBLIC, ownerAffiliations:OWNER){totalCount}
    contributionsCollection{ totalCommitContributions totalPullRequestContributions totalIssueContributions
      totalPullRequestReviewContributions totalRepositoriesWithContributedPullRequests totalRepositoriesWithContributedCommits } } }"""
_LABEL_EVENTS = "... on LabeledEvent{createdAt label{name} actor{login}} ... on UnlabeledEvent{createdAt label{name} actor{login}}"
_PR_REF = "number state isDraft createdAt author{login} repository{nameWithOwner}"

# `last:` everywhere: on a long discussion the recent part is the one that decides (answers, agreements, the
# bot's own marker).
_PR_QUERY = """
query($owner:String!,$name:String!,$number:Int!){ repository(owner:$owner,name:$name){ isPrivate pullRequest(number:$number){
  number url title body state isDraft createdAt updatedAt authorAssociation additions deletions changedFiles
  baseRefName headRefOid headRepository{nameWithOwner} reviewDecision mergeable mergeStateStatus milestone{title}
  %(a)s
  labels(first:60){nodes{name}}
  closingIssuesReferences(first:10){totalCount nodes{number repository{nameWithOwner}}}
  comments(last:60){totalCount nodes{ %(c)s }}
  reviews(last:40){nodes{ databaseId author{login __typename} authorAssociation state body createdAt commit{oid} }}
  reviewThreads(last:60){nodes{ isResolved isOutdated comments(last:12){nodes{ %(c)s }} }}
  commits(last:1){nodes{commit{committedDate statusCheckRollup{state contexts(first:100){totalCount nodes{ __typename
    ... on CheckRun{name status conclusion startedAt} ... on StatusContext{context state createdAt} }}}}}}
  timelineItems(last:100,itemTypes:[LABELED_EVENT,UNLABELED_EVENT]){nodes{ __typename %(l)s }}
}}}""" % {"c": _COMMENT, "a": _AUTHOR, "l": _LABEL_EVENTS}

_ISSUE_QUERY = """
query($owner:String!,$name:String!,$number:Int!){ repository(owner:$owner,name:$name){ isPrivate issue(number:$number){
  number url title body state createdAt updatedAt authorAssociation
  %(a)s
  labels(first:60){nodes{name}}
  assignees(first:30){totalCount nodes{login}}
  comments(last:60){totalCount nodes{ %(c)s }}
  timelineItems(last:100,itemTypes:[CROSS_REFERENCED_EVENT,CONNECTED_EVENT,DISCONNECTED_EVENT,LABELED_EVENT,UNLABELED_EVENT]){nodes{ __typename
    ... on CrossReferencedEvent{ willCloseTarget source{ ... on PullRequest{ %(p)s } } }
    ... on ConnectedEvent{ subject{ ... on PullRequest{ %(p)s } } }
    ... on DisconnectedEvent{ subject{ ... on PullRequest{ %(p)s } } }
    %(l)s }}
}}}""" % {"c": _COMMENT, "a": _AUTHOR, "l": _LABEL_EVENTS, "p": _PR_REF}

# Without the author's public profile figures, which are the slow part of the query: used when they are known
# from an earlier look, and for linked issues, where they are not used at all.
_AUTHOR_SLIM = "author{ login __typename }"
_PR_QUERY_SLIM = _PR_QUERY.replace(_AUTHOR, _AUTHOR_SLIM)
_ISSUE_QUERY_SLIM = _ISSUE_QUERY.replace(_AUTHOR, _AUTHOR_SLIM)
assert _AUTHOR not in _PR_QUERY_SLIM and _AUTHOR not in _ISSUE_QUERY_SLIM

_SEARCH = """
query($q:String!,$n:Int!,$after:String){ search(query:$q,type:ISSUE,first:$n,after:$after){ pageInfo{hasNextPage endCursor} nodes{ __typename
  ... on PullRequest{ number title isDraft createdAt updatedAt authorAssociation lastEditedAt editor{login} author{login __typename}
    labels(first:60){nodes{name}} %(pr)s }
  ... on Issue{ number title createdAt updatedAt authorAssociation lastEditedAt editor{login} author{login __typename}
    labels(first:60){nodes{name}} %(issue)s }
}}}"""
# The timeline is needed only to tell whether the author acted after a label was put on: the searches for new
# items and for re-triage requests leave it out, which makes them much smaller.
_SEARCH_QUERY_TIMELINE = _SEARCH % {"pr": """timelineItems(last:100,itemTypes:[LABELED_EVENT,ISSUE_COMMENT,PULL_REQUEST_COMMIT,PULL_REQUEST_REVIEW,HEAD_REF_FORCE_PUSHED_EVENT]){nodes{ __typename
      ... on LabeledEvent{createdAt label{name}} ... on IssueComment{createdAt author{login}}
      ... on PullRequestCommit{commit{committedDate}} ... on PullRequestReview{createdAt author{login}}
      ... on HeadRefForcePushedEvent{createdAt} }}""", "issue": """timelineItems(last:100,itemTypes:[LABELED_EVENT,ISSUE_COMMENT]){nodes{ __typename
      ... on LabeledEvent{createdAt label{name}} ... on IssueComment{createdAt author{login}} }}"""}
_SEARCH_QUERY = _SEARCH % {"pr": "", "issue": ""}


def _login(node) -> str:
    return ((node or {}).get("author") or {}).get("login") or "ghost"


def _is_bot(node) -> bool:
    a = (node or {}).get("author") or {}
    return a.get("__typename") == "Bot" or str(a.get("login", "")).endswith("[bot]")


def _comment(c: dict) -> dict:
    return {"author": _login(c), "association": c.get("authorAssociation"), "is_bot": _is_bot(c), "is_committer": False,
            "body": c.get("body") or "", "created_at": c.get("createdAt")}


def _label_events(nodes) -> list[dict]:
    return [{"label": n["label"]["name"], "at": n["createdAt"], "actor": (n.get("actor") or {}).get("login"),
             "added": n["__typename"] == "LabeledEvent"}
            for n in nodes if n.get("__typename") in ("LabeledEvent", "UnlabeledEvent") and n.get("label")]


def _profile(author: dict | None) -> dict | None:
    """The public profile figures, as fetched, or as an earlier look found them."""
    if not author or author.get("__typename") != "User":
        return None
    if "contributionsCollection" not in author:
        known = _cache.get(("profile", (author.get("login") or "").lower()))
        return dict(known) if known else None
    c = author["contributionsCollection"]
    return {
        "created_at": author.get("createdAt"), "name": author.get("name"), "company": author.get("company"),
        "bio": author.get("bio"), "followers": author["followers"]["totalCount"],
        "public_repos": author["repositories"]["totalCount"],
        "public_contributions": c["totalCommitContributions"] + c["totalPullRequestContributions"]
        + c["totalIssueContributions"] + c["totalPullRequestReviewContributions"],
        "repos_with_prs": c["totalRepositoriesWithContributedPullRequests"],
        "repos_with_commits": c["totalRepositoriesWithContributedCommits"],
    }


# ---------------------------------------------------------------- author

_cache: dict = {}


def parse_bypass_users(asf_yaml: str) -> set[str]:
    """The logins under `bypass_users:` in .asf.yaml, lower-cased."""
    users: set[str] = set()
    lines = asf_yaml.splitlines()
    for i, line in enumerate(lines):
        if not re.match(r"^\s*bypass_users:\s*(#.*)?$", line):
            continue
        for entry in lines[i + 1:]:
            m = re.match(r"^\s*-\s*['\"]?([\w.-]+)['\"]?\s*(#.*)?$", entry)
            if m:
                users.add(m.group(1).lower())
            elif entry.strip() and not entry.strip().startswith("#"):
                break
    return users


# Files of the default branch that carry rules (.asf.yaml, the title workflow). They change rarely, so the text an
# earlier run read is kept in the state. It is used only when it is still what the branch has: its git blob hash
# must equal the one GitHub reports now, which one small request answers for all of them. A copy that is stale, or
# that somebody put into the state, never matches.
_stored_files: dict = {}
_FILE_CHARS = 100_000


def import_files(files) -> None:
    _stored_files.clear()
    if isinstance(files, dict):
        _stored_files.update({p: t for p, t in files.items() if isinstance(p, str) and isinstance(t, str)
                              and len(t) <= _FILE_CHARS and re.fullmatch(r"[\w./-]{1,200}", p)
                              and ".." not in p and not p.startswith("/")})


def export_files(repo: str) -> dict:
    return {k[2]: v for k, v in _cache.items() if isinstance(k, tuple) and len(k) == 3 and k[0] == "file" and k[1] == repo
            and isinstance(v, str) and len(v) <= _FILE_CHARS}


def _blob_hash(text: str) -> str:
    data = text.encode()
    return hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()


def _verify_stored_files(repo: str) -> None:
    """Take over the stored copies that are still current. Once per run."""
    if ("files-verified", repo) in _cache:
        return
    _cache[("files-verified", repo)] = True
    paths = sorted(_stored_files)[:10]
    if not paths:
        return
    owner, name = repo.split("/")
    try:
        found = gh.graphql("query($owner:String!,$name:String!){ repository(owner:$owner,name:$name){ " + " ".join(
            f"f{n}: object(expression:{json.dumps('HEAD:' + p)}){{ oid }}" for n, p in enumerate(paths)) + " } }",
            {"owner": owner, "name": name})["repository"]
    except gh.GitHubError:
        return
    for n, p in enumerate(paths):
        if (found.get(f"f{n}") or {}).get("oid") == _blob_hash(_stored_files[p]):
            _cache.setdefault(("file", repo, p), _stored_files[p])


def repo_file(repo: str, path: str) -> str:
    """The text of a file on the default branch (never a PR's copy). Read as text; nothing of it is run."""
    _verify_stored_files(repo)
    key = ("file", repo, path)
    if key not in _cache:
        _cache[key] = gh.rest("GET", f"repos/{repo}/contents/{path}", accept="application/vnd.github.raw", raw=True)
    return _cache[key]


def bypass_users(repo: str) -> set[str]:
    """Logins in `bypass_users` of .asf.yaml on the default branch (never the PR's copy)."""
    key = ("bypass", repo)
    if key not in _cache:
        try:
            _cache[key] = parse_bypass_users(repo_file(repo, ".asf.yaml"))
        except gh.GitHubError as e:
            _cache[key] = set() if e.status == 404 else None
    return _cache[key]


def permission(repo: str, login: str) -> str | None:
    """The author's base permission on the repository (admin, write, read, none), or None when it cannot be read.

    The base `permission` is used, not `role_name`: a custom role name says nothing about write access.
    """
    key = ("perm", repo, login.lower())
    if key not in _cache:
        try:
            _cache[key] = gh.rest("GET", f"repos/{repo}/collaborators/{login}/permission").get("permission")
        except gh.GitHubError as e:
            _cache[key] = "none" if e.status == 404 else None
    return _cache[key]


def is_committer(repo: str, login: str) -> bool | None:
    p = permission(repo, login)
    return None if p is None else p in WRITE_PERMISSIONS


def bot_logins(cfg: dict) -> set[str]:
    """The identities whose comments carry the triage marker: the configured bot and whoever runs this."""
    if "bots" not in _cache:
        logins = {x.lower() for x in cfg["bot_logins"]}
        try:
            logins.add(gh.graphql("query{viewer{login}}")["viewer"]["login"].lower().removesuffix("[bot]"))
        except gh.GitHubError:
            pass
        _cache["bots"] = logins
    return _cache["bots"]


def _history(repo: str, login: str) -> dict | None:
    """The author's merged and open pull requests and issues in the repository. None when it cannot be read."""
    key = ("hist", repo, login.lower())
    if key not in _cache:
        try:
            d = gh.graphql(
                "query($m:String!,$o:String!,$i:String!){ m:search(query:$m,type:ISSUE){issueCount}"
                " o:search(query:$o,type:ISSUE){issueCount} i:search(query:$i,type:ISSUE){issueCount} }",
                {"m": f"repo:{repo} is:pr is:merged author:{login}", "o": f"repo:{repo} is:pr is:open author:{login}",
                 "i": f"repo:{repo} is:issue author:{login}"})
            _cache[key] = {"merged_prs": d["m"]["issueCount"], "open_prs": d["o"]["issueCount"], "issues_authored": d["i"]["issueCount"]}
        except gh.GitHubError:
            return None
    return _cache[key]


# ---------------------------------------------------------------- facts about people, kept between runs

_HIST_KEYS = ("merged_prs", "open_prs", "issues_authored")
_imported: set = set()  # what in _cache came from the state of an earlier run, not from GitHub in this one
_PROFILE_KEYS = ("created_at", "followers", "public_repos", "public_contributions", "repos_with_prs", "repos_with_commits")


def export_people(repo: str) -> dict:
    """The lookups about people that the next run may reuse: {"hist|login": {...}, "profile|login": {figures}}.

    A person's permission is never among them, in either direction. Write access is what makes someone a committer
    for the tool (ranked only, and able to agree to a hand-over), and a stored "read" would keep a new committer
    out for a day: it is read from GitHub in every run.
    """
    out = {}
    for key, value in _cache.items():
        if isinstance(key, tuple) and len(key) == 3 and key[1] == repo:
            if key[0] == "hist" and isinstance(value, dict):
                out[f"hist|{key[2]}"] = {k: value[k] for k in _HIST_KEYS}
        elif isinstance(key, tuple) and len(key) == 2 and key[0] == "profile":
            out[f"profile|{key[1]}"] = dict(value)
    return out


def import_people(repo: str, people: dict, trust_at: int | None = None) -> None:
    """Take over what an earlier run looked up. Every entry is checked: the file is not trusted."""
    for name, value in people.items():
        kind, _, login = str(name).partition("|")
        if not re.fullmatch(r"[a-z0-9-]{1,39}(\[bot\])?", login):
            continue
        # A count that would make the author "known" is not taken from a file: like write access, it is read again.
        if kind == "hist" and isinstance(value, dict) and all(isinstance(value.get(k), int) and value[k] >= 0 for k in _HIST_KEYS) \
                and (trust_at is None or value["merged_prs"] < trust_at):
            if ("hist", repo, login) not in _cache:
                _cache[("hist", repo, login)] = {k: value[k] for k in _HIST_KEYS}
                _imported.add(("hist", repo, login))
        elif kind == "profile" and isinstance(value, dict) and isinstance(value.get("created_at"), (str, type(None))) \
                and all(isinstance(value.get(k), int) and value[k] >= 0 for k in _PROFILE_KEYS[1:]):
            if ("profile", login) not in _cache:
                _cache[("profile", login)] = {k: value[k] for k in _PROFILE_KEYS}
                _imported.add(("profile", login))


def refresh_person(repo: str, login: str) -> None:
    """Forget what the state said about this person: the next look reads it from GitHub."""
    login = login.lower()
    for key in (("hist", repo, login), ("profile", login), ("author", repo, login)):
        _cache.pop(key, None)
        _imported.discard(key)


def author_info(repo: str, node: dict) -> dict:
    """Who wrote the item: permission on the repository, history in it, and the public profile figures."""
    login = _login(node)
    is_bot = _is_bot(node)
    key = ("author", repo, login.lower())
    if key not in _cache:
        info = {"login": login, "is_bot": is_bot, "permission": None, "is_committer": None, "bypass_user": False,
                "merged_prs": None, "open_prs": None, "issues_authored": None, "unread": []}
        if not is_bot and login != "ghost":
            info["permission"] = permission(repo, login)
            info["is_committer"] = is_committer(repo, login)
            if info["is_committer"] is None:
                info["unread"].append("the author's permission on the repository")
            bypass = bypass_users(repo)
            if bypass is None:
                info["unread"].append("bypass_users in .asf.yaml")
            info["bypass_user"] = login.lower() in (bypass or set())
            history = _history(repo, login)
            if history is None:
                info["unread"].append("the author's history in the repository")
            else:
                info.update(history)
        _cache[key] = info
    out = dict(_cache[key])
    out["association"] = node.get("authorAssociation")
    out["profile"] = _profile(node.get("author"))
    if out["profile"] and "contributionsCollection" in (node.get("author") or {}):
        # Only the figures the account rules use: no name, company or bio is kept.
        _cache[("profile", login.lower())] = {k: out["profile"].get(k) for k in _PROFILE_KEYS}
        _imported.discard(("profile", login.lower()))
    out["from_state"] = ("hist", repo, login.lower()) in _imported or ("profile", login.lower()) in _imported
    return out


def _mark_committers(repo: str, comments: list[dict]) -> None:
    """Set `is_committer` on comments by people with write access (one cached lookup per person)."""
    for c in comments:
        if not c["is_bot"] and c["association"] in WRITE_ASSOCIATIONS:
            c["is_committer"] = bool(is_committer(repo, c["author"]))


# ---------------------------------------------------------------- items


def _label_facts(repo: str, labels: list[str], events: list[dict], cfg: dict) -> dict:
    """Who put on the labels that steer the tool. A label counts by who added it last."""
    L = cfg["labels"]

    def added_by(name):
        if name not in labels:
            return None
        return next((e["actor"] for e in reversed(events) if e["label"] == name and e["added"]), None)

    retriage, need_info = added_by(L["retriage"]), added_by(L["need_info"])
    return {
        # Re-triage is a committer's request. When the event is out of the timeline window the label is honoured:
        # only people with triage rights can label at all.
        "retriage_requested": L["retriage"] in labels and (retriage is None or bool(is_committer(repo, retriage))),
        "need_info_by_bot": bool(need_info) and need_info.lower().removesuffix("[bot]") in bot_logins(cfg),
        # A person took the oversight flag off: that is a maintainer's decision, and the tool does not undo it.
        "accountability_lifted": _removed_by_person(events, L["accountability"], cfg),
    }


def _removed_by_person(events: list[dict], name: str, cfg: dict) -> bool:
    last = next((e for e in reversed(events) if e["label"] == name), None)
    # By the configured bot logins only, not by whoever runs the tool: a maintainer who runs it by hand and also
    # takes the label off by hand has decided as a person.
    return bool(last) and not last["added"] and bool(last["actor"]) \
        and last["actor"].lower().removesuffix("[bot]") not in {x.lower() for x in cfg["bot_logins"]}


def find_marker(comments: list[dict], bots: set[str]) -> dict | None:
    """The state the bot left in its latest comment or review.

    Only a comment by the bot itself counts, and in it the LAST marker: the genuine one is appended at the end,
    so text that got into the body earlier cannot take its place. A malformed marker is ignored.
    """
    for c in sorted(comments, key=lambda c: c["created_at"] or "", reverse=True):
        if c["author"].lower().removesuffix("[bot]") not in bots:
            continue
        found = _MARKER_RE.findall(c["body"])
        if not found:
            continue
        try:
            state = json.loads(found[-1])
        except ValueError:
            continue
        requests = state.get("requests") if isinstance(state, dict) else None
        if not isinstance(requests, list) or not all(isinstance(x, str) for x in requests):
            continue
        return {"requests": requests, "round": state["round"] if isinstance(state.get("round"), int) else 1,
                "closed": state.get("closed") is True,
                "head": str(state.get("head", ""))[:40], "at": c["created_at"]}
    return None


def _linked_issue(repo: str, number: int) -> dict | None:
    """An issue of this repository with the open PRs that would close it. None when there is no such issue.
    Raises GitHubError when it cannot be read."""
    owner, name = repo.split("/")
    # The number may be a pull request: that is an error on `issue`, and means "not an issue".
    i = gh.graphql(_ISSUE_QUERY_SLIM, {"owner": owner, "name": name, "number": number}, tolerate=("issue",))["repository"]["issue"]
    if not i:
        return None
    # Only PRs that would close the issue count as work on it: a mention is not a claim.
    prs: dict[int, dict] = {}
    for n in i["timelineItems"]["nodes"]:
        t = n.get("__typename")
        p = n.get("source") or n.get("subject") or {}
        if not p.get("number") or (p.get("repository") or {}).get("nameWithOwner") != repo:
            continue
        if t == "DisconnectedEvent":
            prs.pop(p["number"], None)
        elif p.get("state") == "OPEN" and (t == "ConnectedEvent" or n.get("willCloseTarget")):
            prs[p["number"]] = {"number": p["number"], "author": _login(p), "created_at": p["createdAt"], "is_draft": p["isDraft"]}
    comments = [_comment(c) for c in i["comments"]["nodes"]]
    _mark_committers(repo, comments)
    return {
        "number": i["number"], "url": i["url"], "title": i["title"], "body": i["body"] or "", "state": i["state"],
        "author": _login(i), "created_at": i["createdAt"], "updated_at": i["updatedAt"],
        "labels": [x["name"] for x in i["labels"]["nodes"]],
        "assignees": [a["login"] for a in i["assignees"]["nodes"]],
        # Not everything that could show an agreement or an assignment was read: nothing is enforced on it.
        "partial": i["assignees"]["totalCount"] > len(i["assignees"]["nodes"]) or i["comments"]["totalCount"] > len(i["comments"]["nodes"]),
        "willing_to_submit_pr": S.willing_to_submit_pr(i["body"]),
        "open_prs": sorted(prs.values(), key=lambda p: p["number"]),
        "comments": comments,
    }


def _is_fork_of(candidate: str, repo: str) -> bool | None:
    """Is `candidate` a fork of `repo`? None when it cannot be read."""
    key = ("fork", candidate.lower(), repo.lower())
    if key not in _cache:
        try:
            r = gh.rest("GET", f"repos/{candidate}")
            names = {((r.get(k) or {}).get("full_name") or "").lower() for k in ("parent", "source")}
            _cache[key] = bool(r.get("fork")) and repo.lower() in names
        except gh.GitHubError as e:
            _cache[key] = False if e.status == 404 else None
    return _cache[key]


# The full Pulsar CI. Other workflows that run in a fork (Copilot's code review, the title check) test nothing.
PERSONAL_CI_WORKFLOW = ".github/workflows/pulsar-ci.yaml"
# Jobs of that workflow that run also when everything else is skipped.
_NOT_TEST_JOBS = ("Preconditions", "Pulsar CI checks completed")


def _is_personal_ci(run: dict) -> bool:
    return (run.get("path") or "").split("@")[0] == PERSONAL_CI_WORKFLOW


def _jobs_ran(repo: str, runs: list[dict]) -> int | None:
    """How many build and test jobs ran in the first of the finished runs that has any. None when that is not known:
    a run is still in progress, or the jobs could not be read."""
    if any(x.get("status") != "completed" for x in runs):
        return None
    for x in runs:
        try:
            jobs = gh.rest("GET", f"repos/{repo}/actions/runs/{x['id']}/jobs?per_page=100").get("jobs", [])
        except gh.GitHubError:
            return None
        ran = sum(1 for j in jobs if j.get("conclusion") not in ("skipped", "cancelled", None) and j.get("name") not in _NOT_TEST_JOBS)
        if ran:
            return ran
    return 0


def verify_fork_ci(claims: list[dict], head_sha: str, repo: str | None = None) -> list[dict]:
    """Does the fork PR or workflow run the author points at exist, is it for this head, and did it pass?

    Only links into a fork of `repo` are Personal CI: a PR or a run in another project of the author says nothing.
    Only runs of the Pulsar CI workflow count: `runs` is their number and `other_runs` that of the other workflows.
    `jobs` is how many of its build and test jobs ran (None: not known).
    `conclusion` is "success" only when at least one run succeeded and none failed; all-skipped is "none".
    """
    out = []
    for c in claims[-4:]:  # the latest links: an earlier one is usually for an earlier commit
        if repo and _is_fork_of(c["repo"], repo) is False:
            continue
        r = {"url": c["url"], "kind": c["kind"], "exists": False, "for_this_head": None, "conclusion": None}
        try:
            if c["kind"] == "run":
                run = gh.rest("GET", f"repos/{c['repo']}/actions/runs/{c['id']}")
                ours = _is_personal_ci(run)
                r.update(exists=True, for_this_head=run.get("head_sha") == head_sha,
                         conclusion=(run.get("conclusion") or run.get("status")) if ours else "none",
                         jobs=_jobs_ran(c["repo"], [run]) if ours else 0)
            else:
                pr = gh.rest("GET", f"repos/{c['repo']}/pulls/{c['id']}")
                sha = pr["head"]["sha"]
                found = gh.rest("GET", f"repos/{c['repo']}/actions/runs?head_sha={sha}&per_page=100").get("workflow_runs", [])
                runs = [x for x in found if _is_personal_ci(x)]
                concl = [x.get("conclusion") or x.get("status") for x in runs]
                done = [x for x in concl if x != "skipped"]
                r.update(exists=True, for_this_head=sha == head_sha, runs=len(runs),
                         other_runs=len(found) - len(runs), jobs=_jobs_ran(c["repo"], runs),
                         conclusion=("none" if not done else "failure" if any(x in ("failure", "timed_out", "cancelled") for x in done)
                                     else "success" if all(x == "success" for x in done) else "in_progress"))
        except gh.GitHubError as e:
            r["error"] = "not found" if e.status == 404 else f"HTTP {e.status}"
        out.append(r)
    return out


def regression_prs(repo: str, numbers: list[int]) -> list[dict]:
    """The merged pull requests among `numbers`, with their authors: [{number, author}]."""
    out = []
    for n in numbers:
        try:
            p = gh.rest("GET", f"repos/{repo}/pulls/{n}")
        except gh.GitHubError:
            continue  # an issue, or gone
        if p.get("merged_at"):
            out.append({"number": n, "author": (p.get("user") or {}).get("login") or "ghost"})
    return out


MAX_LINKED_ISSUES = 5


def _checks(rollup: dict | None) -> dict:
    """The checks on the head commit: how many ran, and which ones failed, were cancelled or are still running."""
    out = {"state": (rollup or {}).get("state"), "total": 0, "failed": [], "cancelled": 0, "pending": 0}
    contexts = (rollup or {}).get("contexts") or {}
    # A check that was run again is listed once per run: only its latest run says where the head stands.
    latest: dict[tuple, dict] = {}
    for n in contexts.get("nodes") or []:
        key = (n.get("__typename"), n.get("name") or n.get("context"))
        at = n.get("startedAt") or n.get("createdAt") or ""
        if key not in latest or at >= (latest[key].get("startedAt") or latest[key].get("createdAt") or ""):
            latest[key] = n
    listed = len(contexts.get("nodes") or [])
    out["total"] = len(latest) + max(0, (contexts.get("totalCount") or 0) - listed)
    for n in latest.values():
        if n.get("__typename") == "CheckRun":
            name, done, result = n.get("name"), n.get("status") == "COMPLETED", n.get("conclusion")
        else:
            name, done, result = n.get("context"), n.get("state") not in ("PENDING", "EXPECTED"), n.get("state")
        if not done:
            out["pending"] += 1
        elif result in ("FAILURE", "TIMED_OUT", "ERROR", "STARTUP_FAILURE", "ACTION_REQUIRED"):
            out["failed"].append(str(name)[:80])
        elif result == "CANCELLED":
            out["cancelled"] += 1
    return out


def _profile_known(author: str | None) -> bool:
    return bool(author) and ("profile", author.lower()) in _cache


def collect_pr(repo: str, number: int, cfg: dict, author: str | None = None) -> dict:
    """`author`: the login the search gave. When that account's profile figures are known, they are not fetched."""
    owner, name = repo.split("/")
    # The check rollup needs permissions a token may not have; without it the failing-CI rule is simply off.
    slim = _profile_known(author)
    variables, tolerate = {"owner": owner, "name": name, "number": number}, ("statusCheckRollup", "contexts")
    data = gh.graphql(_PR_QUERY_SLIM if slim else _PR_QUERY, variables, tolerate=tolerate)["repository"]
    if slim and data["pullRequest"] and _login(data["pullRequest"]).lower() != author.lower():
        data = gh.graphql(_PR_QUERY, variables, tolerate=tolerate)["repository"]  # not the expected author
    p = data["pullRequest"]
    if not p:
        raise gh.GitHubError(404, f"no pull request #{number} in {repo}")
    limit = cfg["limits"]["files"]
    raw_files = gh.rest_all(f"repos/{repo}/pulls/{number}/files", limit)
    files = [{"path": f["filename"], "previous_path": f.get("previous_filename"), "status": f["status"],
              "additions": f["additions"], "deletions": f["deletions"], "patch": f.get("patch") or ""} for f in raw_files]
    comments = [_comment(c) for c in p["comments"]["nodes"]]
    reviews = [{**_comment(r), "state": r["state"], "id": r.get("databaseId"), "commit": (r.get("commit") or {}).get("oid")}
               for r in p["reviews"]["nodes"]]
    threads = [{"is_resolved": t["isResolved"], "is_outdated": t["isOutdated"],
                "comments": [_comment(c) for c in t["comments"]["nodes"]]} for t in p["reviewThreads"]["nodes"]]
    _mark_committers(repo, comments + reviews + [c for t in threads for c in t["comments"]])
    author = author_info(repo, p)
    incomplete = list(author["unread"])
    if p["changedFiles"] > len(files):
        incomplete.append(f"the changed files ({len(files)} of {p['changedFiles']} read)")
    # Only issues of this repository: a closing reference to another repository's issue has a number that means
    # something else here.
    closing = p["closingIssuesReferences"]
    confirmed = {n["number"] for n in closing["nodes"] if n["repository"]["nameWithOwner"] == repo}
    issue_numbers = sorted({n["number"] for n in closing["nodes"] if n["repository"]["nameWithOwner"] == repo}
                           | set(S.referenced_issues(p["body"], repo)))
    if len(issue_numbers) > MAX_LINKED_ISSUES or closing["totalCount"] > len(closing["nodes"]):
        incomplete.append(f"the linked issues (more than {MAX_LINKED_ISSUES})")
    linked = []
    for n in issue_numbers[:MAX_LINKED_ISSUES]:
        try:
            issue = _linked_issue(repo, n)
        except gh.GitHubError:
            incomplete.append(f"linked issue #{n}")
            continue
        if issue:
            # Only a reference that GitHub itself treats as closing the issue makes this PR a claim on it.
            issue["closing"] = n in confirmed
            linked.append(issue)
    last = (p["commits"]["nodes"] or [{}])[-1].get("commit") or {}
    own_texts = [p["body"] or ""] + [c["body"] for c in comments + reviews if c["author"] == author["login"]]
    # The blame has to be in the PR's own words: a linked issue may list several problems with different causes.
    blamed = S.regression_refs([p["title"], p["body"] or ""], exclude={number, *issue_numbers})
    bots = bot_logins(cfg)
    labels, events = [x["name"] for x in p["labels"]["nodes"]], _label_events(p["timelineItems"]["nodes"])
    return {
        "kind": "pr", "repo": repo, "private": data["isPrivate"], "number": p["number"], "url": p["url"], "title": p["title"],
        "body": p["body"] or "", "state": p["state"], "is_draft": p["isDraft"], "created_at": p["createdAt"],
        "updated_at": p["updatedAt"], "base": p["baseRefName"], "head_sha": p["headRefOid"],
        "head_repo": (p.get("headRepository") or {}).get("nameWithOwner"),
        "additions": p["additions"], "deletions": p["deletions"], "changed_files": p["changedFiles"],
        "labels": labels, "author": author, "files": files,
        "last_commit_at": last.get("committedDate"), "ci_state": (last.get("statusCheckRollup") or {}).get("state"),
        "ci": _checks(last.get("statusCheckRollup")), "review_decision": p.get("reviewDecision"),
        "mergeable": p.get("mergeable"), "merge_state": p.get("mergeStateStatus"), "milestone": (p.get("milestone") or {}).get("title"),
        "comments": comments, "reviews": reviews, "review_threads": threads,
        "label_events": events, **_label_facts(repo, labels, events, cfg),
        "linked_issues": linked, "regression_prs": regression_prs(repo, blamed),
        "fork_ci": verify_fork_ci(S.fork_ci_claims(own_texts, author["login"]), p["headRefOid"], repo),
        "previous": find_marker(comments + reviews, bots),
        # The bot's own blocking reviews that are still in force: dismissed once their reason is gone.
        "bot_blocking_reviews": [r["id"] for r in reviews if r["state"] == "CHANGES_REQUESTED" and r["id"]
                                 and r["author"].lower().removesuffix("[bot]") in bots and _MARKER_RE.search(r["body"])],
        "incomplete": incomplete,
    }


def collect_issue(repo: str, number: int, cfg: dict, author: str | None = None) -> dict:
    owner, name = repo.split("/")
    slim = _profile_known(author)
    data = gh.graphql(_ISSUE_QUERY_SLIM if slim else _ISSUE_QUERY, {"owner": owner, "name": name, "number": number})["repository"]
    if slim and data["issue"] and _login(data["issue"]).lower() != author.lower():
        data = gh.graphql(_ISSUE_QUERY, {"owner": owner, "name": name, "number": number})["repository"]
    i = data["issue"]
    if not i:
        raise gh.GitHubError(404, f"no issue #{number} in {repo}")
    comments = [_comment(c) for c in i["comments"]["nodes"]]
    author = author_info(repo, i)
    labels, events = [x["name"] for x in i["labels"]["nodes"]], _label_events(i["timelineItems"]["nodes"])
    return {
        "kind": "issue", "repo": repo, "private": data["isPrivate"], "number": i["number"], "url": i["url"], "title": i["title"],
        "body": i["body"] or "", "state": i["state"], "created_at": i["createdAt"], "updated_at": i["updatedAt"],
        "labels": labels, "author": author,
        "assignees": [a["login"] for a in i["assignees"]["nodes"]], "comments": comments,
        "label_events": events, **_label_facts(repo, labels, events, cfg), "previous": find_marker(comments, bot_logins(cfg)),
        "incomplete": list(author["unread"]),
    }


def title_rules(repo: str, cfg: dict) -> dict | None:
    """The title rules of the repository: the inputs of the semantic pull request action in the workflow file on
    the default branch (never the PR's copy). The file is read as text, nothing of it is run. None when it cannot
    be read or has no rules: the built-in copy is used then."""
    key = ("title-rules", repo)
    if key not in _cache:
        try:
            _cache[key] = S.parse_title_rules(repo_file(repo, cfg["title_rules_file"]))
        except gh.GitHubError:
            _cache[key] = None
    return _cache[key]


# Since when the template of the default branch has the Human oversight confirmation. Found from the template's
# history once and kept in the state between runs, with the template's git blob hash. While the template has the
# line, the time is not looked up again, whatever else changes in the template. Without the line there is no time.
_stored_facts: dict = {}
_TEMPLATE_COMMITS = 20
_STAMP_RE = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ"


def import_facts(facts) -> None:
    _stored_facts.clear()
    f = facts.get("oversight_box") if isinstance(facts, dict) else None
    # The entry is from an artifact: it is used only when it has the shape this script writes.
    if isinstance(f, dict) and re.fullmatch(r"[0-9a-f]{40}", str(f.get("blob"))) and isinstance(f.get("since"), str) \
            and re.fullmatch(r"|\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", f["since"]) \
            and (f["since"] == "" or f["since"] <= datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")):
        _stored_facts["oversight_box"] = {"blob": f["blob"], "since": f["since"]}
    f = facts.get("in_use") if isinstance(facts, dict) else None
    if isinstance(f, dict) and isinstance(f.get("since"), str) and re.fullmatch(_STAMP_RE, f["since"]) \
            and f["since"] <= datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"):
        _stored_facts["in_use"] = {"since": f["since"]}


def export_facts() -> dict:
    return dict(_stored_facts)


def oversight_since(repo: str, cfg: dict) -> str:
    """The time from which pull requests are expected to carry the Human oversight confirmation: when the line came
    into the pull request template of the default branch (the commit time), plus a grace period for descriptions
    made from an older copy. Empty: the template does not have it, or it could not be found out, so it is not
    asked for. Never read from a PR's copy of the template."""
    key = ("oversight-since", repo)
    if key in _cache:
        return _cache[key]
    path = cfg["pr_template_file"]
    since = ""
    try:
        text = repo_file(repo, path)
        blob, known = _blob_hash(text), _stored_facts.get("oversight_box")
        if known and known["blob"] == blob:
            since = known["since"]
        elif known and known["since"] and S.has_oversight_box(text):
            # The template changed and still has the line: the time it came in is the same.
            since = known["since"]
            _stored_facts["oversight_box"] = {"blob": blob, "since": since}
        else:
            if S.has_oversight_box(text):
                # The commits that changed the template, newest first. The line is there now: go back to the first
                # of them that does not have it. The one after it brought the line in.
                commits = gh.rest("GET", f"repos/{repo}/commits?path={path}&per_page={_TEMPLATE_COMMITS}")
                for n, c in enumerate(commits):
                    if n and not S.has_oversight_box(gh.rest("GET", f"repos/{repo}/contents/{path}?ref={c['sha']}",
                                                             accept="application/vnd.github.raw", raw=True)):
                        break
                    since = c["commit"]["committer"]["date"]
            _stored_facts["oversight_box"] = {"blob": blob, "since": since}
    except (gh.GitHubError, KeyError, TypeError):
        since = ""
    t = S.parse_time(since) if re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", since) else None
    since = ""
    if t:
        since = (t + timedelta(hours=cfg["thresholds"]["oversight_checkbox_grace_hours"])).strftime("%Y-%m-%dT%H:%M:%SZ")
    _cache[key] = since
    return since


def collect(repo: str, kind: str, number: int, cfg: dict, author: str | None = None) -> dict:
    if kind != "pr":
        return collect_issue(repo, number, cfg, author)
    item = collect_pr(repo, number, cfg, author)
    # A time given in the configuration wins; otherwise it is found from the template's history.
    item["oversight_since"] = "" if cfg.get("oversight_checkbox_since") or not cfg.get("pr_template_file") \
        else oversight_since(repo, cfg)
    item["title_rules"] = title_rules(repo, cfg) if cfg.get("title_rules_file") else None
    return item


# ---------------------------------------------------------------- selection


def _author_acted_since(node: dict, since: str, words: bool = True) -> bool:
    """The author commented, reviewed, pushed or edited the description after `since`. `words=False`: only what
    changes the content (a push, an edited description)."""
    me = _login(node)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if node.get("lastEditedAt") and node["lastEditedAt"] > since and (node.get("editor") or {}).get("login") == me:
        return True
    for n in node["timelineItems"]["nodes"]:
        t = n.get("__typename")
        if words and t in ("IssueComment", "PullRequestReview") and _login(n) == me and n["createdAt"] > since:
            return True
        # The commit date is the author's to set: one in the future would count as a response on every run.
        if t == "PullRequestCommit" and since < n["commit"]["committedDate"] <= now:
            return True
        if t == "HeadRefForcePushedEvent" and n["createdAt"] > since:
            return True
    return False


def issues_changed_since(repo: str, since: str) -> set[int] | None:
    """The numbers of the issues that changed since `since`. None when that cannot be told (too many, or an error):
    the caller then trusts nothing that rests on an issue."""
    try:
        # A margin, because the search index can lag behind an edit made just before the last run started.
        since = (datetime.strptime(since, "%Y-%m-%dT%H:%M:%SZ") - timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
        found = gh.graphql("query($q:String!){ search(query:$q,type:ISSUE,first:100){ issueCount nodes{ ... on Issue{number} } } }",
                           {"q": f"repo:{repo} is:issue updated:>={since}"})["search"]
    except (gh.GitHubError, ValueError):
        return None
    if found["issueCount"] > len(found["nodes"]):
        return None
    return {n["number"] for n in found["nodes"] if n}


def issues_since(repo: str, cfg: dict) -> str | None:
    """Issues opened before this time are not picked up as new: the triage starts with the issues that come in
    after it was taken into use, and leaves the backlog alone. The time is the one in the configuration, or else
    the time the workflow that runs the triage came to the default branch (the oldest commit of that file), found
    once and kept in the state between runs. Empty: no such workflow there, so no limit (a run by hand). None: it
    could not be found out, and the caller picks up no new issues in this run."""
    if cfg.get("issues_since"):
        return cfg["issues_since"]
    if not cfg.get("workflow_file"):
        return ""
    key = ("issues-since", repo)
    if key not in _cache:
        known = _stored_facts.get("in_use")
        if known:
            _cache[key] = known["since"]
        else:
            try:
                commits = gh.rest("GET", f"repos/{repo}/commits?path={cfg['workflow_file']}&per_page=100")
                since = commits[-1]["commit"]["committer"]["date"] if commits else ""
                _cache[key] = since if since == "" or re.fullmatch(_STAMP_RE, since) else None
            except (gh.GitHubError, KeyError, TypeError, IndexError):
                _cache[key] = None
            if _cache[key]:
                _stored_facts["in_use"] = {"since": _cache[key]}
    return _cache[key]


def older_issues(repo: str, cfg: dict) -> dict | None:
    """What the run summary says about the issues that `issues_since` leaves out: how many open issues without a
    triage label there are from before that time, and where to see them. None: there is no limit."""
    since = issues_since(repo, cfg)
    if since == "":
        return None
    if since is None:
        return {"since": None}
    q = f"repo:{repo} is:issue is:open {_untriaged(cfg)} created:<{since}"
    try:
        count = gh.graphql("query($q:String!){ search(query:$q, type:ISSUE, first:1){ issueCount } }", {"q": q})["search"]["issueCount"]
    except (gh.GitHubError, KeyError, TypeError):
        count = None
    return {"since": since, "count": count, "url": f"https://github.com/{repo}/issues?q=" + quote(q.split(" ", 1)[1])}


def _untriaged(cfg: dict) -> str:
    L = cfg["labels"]
    return " ".join(f'-label:"{L[k]}"' for k in ("passed", "waiting", "maintainer", "priority_high", "priority_medium", "priority_low"))


def candidates(repo: str, kind: str, cfg: dict, order: str = "updated-desc") -> list[dict]:
    """Open items to look at now, in this order: re-triage requested by a committer, the author responded to a
    request, never triaged, changed after passing. Four searches (the second reads up to five pages), whatever the number of open items; the caller applies
    the limits.

    A committer's pull request that is already ranked carries a priority label and no state label; the third
    search leaves those out so that they cannot fill its page.
    """
    L = cfg["labels"]
    typ = "is:pr draft:false" if kind == "pr" else "is:issue"
    base = f"repo:{repo} {typ} is:open"
    done = _untriaged(cfg)
    # Issues from before the triage was taken into use are not picked up as new. A committer's triage/retriage
    # label still brings one in, and so does asking for it by number.
    since = issues_since(repo, cfg) if kind == "issue" else ""
    if since:
        done += f" created:>={since}"
    searches = [
        ("retriage", f'{base} label:"{L["retriage"]}" sort:updated-desc', 50, 1),
        # Waiting items are filtered after the search (did the author respond?), so one page could be filled by
        # items where only others were active: read on, up to 500.
        ("responded", f'{base} label:"{L["waiting"]}" sort:updated-desc', 100, 5),
        ("new", f"{base} {done} sort:{order}", 100, 1),
        # A state label is not final: what was pushed or edited after it has not been looked at.
        ("changed", f'{base} label:"{L["passed"]}","{L["maintainer"]}" sort:updated-desc', 100, 1),
    ]
    if since is None:
        searches = [s for s in searches if s[0] != "new"]
    out, seen = [], set()
    for reason, q, n, pages in searches:
        nodes, after = [], None
        for _ in range(pages):
            query = _SEARCH_QUERY_TIMELINE if reason in ("responded", "changed") else _SEARCH_QUERY
            found = gh.graphql(query, {"q": q, "n": n, "after": after})["search"]
            nodes += found["nodes"]
            after = found["pageInfo"]["endCursor"]
            if not found["pageInfo"]["hasNextPage"]:
                break
        for node in nodes:
            if not node or node["number"] in seen or _is_bot(node):
                continue
            if reason in ("responded", "changed"):
                mine = (L["waiting"],) if reason == "responded" else (L["passed"], L["maintainer"])
                labeled = [x["createdAt"] for x in node["timelineItems"]["nodes"]
                           if x.get("__typename") == "LabeledEvent" and x["label"]["name"] in mine]
                # The label event fell out of the timeline window: a lot happened since, so look again.
                if labeled and not _author_acted_since(node, max(labeled), words=reason == "responded"):
                    continue
            if reason == "new" and S.days_since(node["createdAt"]) * 1440 < cfg["thresholds"]["min_age_minutes"]:
                continue
            seen.add(node["number"])
            out.append({"kind": kind, "number": node["number"], "reason": reason, "title": node["title"], "author": _login(node),
                        "updated_at": node["updatedAt"],
                        "association": node.get("authorAssociation"), "labels": [x["name"] for x in node["labels"]["nodes"]]})
    return out
