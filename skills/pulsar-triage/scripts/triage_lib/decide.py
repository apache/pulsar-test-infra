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
"""The triage rules: hard signals plus the model's verdict in, a plan of labels and one comment out.

Pure: no network. Most of the plan comes from hard signals alone: the review lane (whose turn it is), the
ranking, and every request except the ones about ownership and accountability.

The model is asked only the questions whose answer can change the plan (see `questions`). Its verdict is a set
of enums and booleans, and every claim that would change the plan needs a QUOTE, which is checked here against
the text of the person who must have said it (see `check_verdict`). A claim without a matching quote has no
effect. The verdict can never by itself cause a close, a "request changes" review, or a statement about a diff.
"""

from __future__ import annotations

import re
from datetime import timezone

from . import signals as S
from . import templates as T

LEVELS = ("none", "some", "strong")
VERDICT_FIELDS = {
    "pr": {
        "low_effort": LEVELS,            # the description and replies show no human thought about the change
        "real_user": LEVELS,             # the author describes their own Pulsar deployment (versions, clusters, incident)
        "confirmed_oversight": (True, False),  # the author answered, in their own words, that they verified the change
        "coordinated_with_issue_author": (True, False),  # the issue's author or a committer agreed to this PR
        "description_covers": tuple(S.ESSENTIALS),  # a list: the parts the description explains, in whatever form
        "security_sensitive": (True, False),
    },
    "issue": {
        "needs_info": ("version", "environment", "reproduction", "logs", "expected_behavior"),  # a list of these
        "is_support_question": (True, False),
        "low_effort": LEVELS,
        "real_user": LEVELS,
        "quality": ("low", "ok", "high"),
        "security_sensitive": (True, False),
        "confidence": ("low", "medium", "high"),
    },
}
LIST_FIELDS = ("needs_info", "description_covers")
# The words that back a claim, copied from the item. Checked by check_verdict.
QUOTE_FIELDS = {"pr": ("low_effort_quote", "real_user_quote", "oversight_quote", "agreement_quote"), "issue": ()}
NEUTRAL = {
    "pr": {"low_effort": "none", "real_user": "none", "confirmed_oversight": False, "coordinated_with_issue_author": False,
           "description_covers": [], "security_sensitive": False, "low_effort_quote": "", "real_user_quote": "", "oversight_quote": "",
           "agreement_quote": "", "note": ""},
    "issue": {"needs_info": [], "is_support_question": False, "low_effort": "none", "real_user": "none", "quality": "ok",
              "security_sensitive": False, "confidence": "low", "note": ""},
}


def validate_verdict(kind: str, v: dict | None) -> tuple[dict, list[str]]:
    """The verdict with every field checked against its allowed values; unknown or invalid fields fall back to neutral."""
    out = dict(NEUTRAL[kind])
    errors = []
    for k, val in (v or {}).items():
        allowed = VERDICT_FIELDS[kind].get(k)
        if k == "note":
            out[k] = S.sanitize(val, 400)
        elif k in QUOTE_FIELDS[kind]:
            out[k] = S.sanitize(val, 400) if isinstance(val, str) else ""
        elif allowed is None:
            errors.append(f"unknown field {k}")
        elif k in LIST_FIELDS:
            if isinstance(val, list) and all(isinstance(x, str) and x in allowed for x in val):
                out[k] = sorted(set(val))
            else:
                errors.append(f"{k} must be a list of {list(allowed)}")
        elif val in allowed and type(val) is type(allowed[0]):
            out[k] = val
        else:
            errors.append(f"{k} must be one of {list(allowed)}")
    return out, errors


# ---------------------------------------------------------------- evidence for the model's claims


def _norm(text) -> str:
    return re.sub(r"[\s`*_>\"'“”‘’]+", " ", str(text or "")).strip().lower()


def _own_words(text) -> str:
    """The text without what it quotes from others (`> ` lines): a person's quote of someone is not their statement."""
    return "\n".join(line for line in str(text or "").splitlines() if not line.lstrip().startswith(">"))


def _quoted(quote: str, texts: list[str]) -> bool:
    """The quote is long enough to mean something and is found, whitespace and markup aside, in one of the texts."""
    q = _norm(quote).strip(" .…")
    return len(q) >= 12 and any(q in _norm(_own_words(t)) for t in texts)


def _said_on_pr(item: dict) -> list[dict]:
    return item.get("comments", []) + item.get("reviews", []) + [c for th in item.get("review_threads", []) for c in th["comments"]]


def author_texts(item: dict, with_description: bool = True) -> list[str]:
    """What the PR's author wrote: the description, their comments, and the issues they reported."""
    me = item["author"]["login"]
    out = [item["body"]] if with_description else []
    out += [c["body"] for c in _said_on_pr(item) if c["author"] == me]
    if with_description:
        for i in item.get("linked_issues", []):
            if i["author"] == me:
                out.append(i["body"])
            out += [c["body"] for c in i.get("comments", []) if c["author"] == me]
    return out


def agreement_texts(item: dict, issue: dict) -> list[str]:
    """What the issue's author or a committer wrote, on the PR or on that issue. Never the PR author's own words."""
    me = item["author"]["login"]

    def counts(c):
        return c["author"] != me and not c.get("is_bot") and (c["author"] == issue["author"] or c.get("is_committer"))
    return [c["body"] for c in _said_on_pr(item) + issue.get("comments", []) if counts(c)]


def check_verdict(item: dict, v: dict) -> tuple[dict, list[str]]:
    """Drop every claim of a PR verdict whose quote is not in the text of the person who must have said it."""
    v = dict(v)
    dropped = []
    mine = author_texts(item)
    if v["low_effort"] == "strong" and not _quoted(v["low_effort_quote"], mine):
        v["low_effort"] = "some"
        dropped.append("low effort")
    if v["real_user"] == "strong" and not _quoted(v["real_user_quote"], mine):
        v["real_user"] = "some"
        dropped.append("real-world usage")
    if v["confirmed_oversight"] and not _quoted(v["oversight_quote"], author_texts(item, with_description=False)):
        v["confirmed_oversight"] = False
        dropped.append("confirmed oversight")
    return v, dropped


# ---------------------------------------------------------------- signals


def _no_jobs(c: dict, paths: list[str]) -> bool:
    """The linked Personal CI finished without running a build or test job. Expected when only documentation changes."""
    return c.get("jobs") == 0 and S.change_kind(paths) not in ("pip", "docs")


def compute_signals(item: dict, cfg: dict) -> dict:
    """Every hard signal for an item. This is what the rules, the judge's dossier and the summary read."""
    t = cfg["thresholds"]
    # The security rule is for undisclosed reports from contributors. It does not apply to committers with write
    # access, and not to what is public already (published CVEs and advisories, library upgrades).
    applies = not item["author"]["is_committer"] and not S.publicly_disclosed(item["title"], item["body"])
    sig = {"account": S.account_signals(item["author"], t), "security_applies": applies,
           "security_wording": applies and S.security_wording(item["title"], item["body"])}
    if item["kind"] == "pr":
        paths = [f["path"] for f in item["files"]]
        # A rename away from a protected path is a change to it as well.
        touched = paths + [f["previous_path"] for f in item["files"] if f.get("previous_path")]
        sig.update(
            title_problem=S.title_problem(item["title"], item.get("title_rules")),
            template={**S.pr_template_check(item["body"]),
                      "readable": len(re.sub(r"\s+", " ", S.strip_comments(item["body"])).strip()) >= t["description_readable_chars"]},
            restricted=S.restricted_files(touched),
            scan_hits=S.scan_files(item["files"]),
            ownership=S.issue_ownership(item, t),
            unanswered=S.unanswered(item, t),
            review=S.review_state(item, t["unanswered_days"]),
            ci=S.ci_status(item, t["ci_full_min_checks"], tuple(t["ci_flaky_checks"]), tuple(t["ci_gate_checks"])),
            change=S.change_kind(paths),
            challenge=S.challenge(item),
            large=item["additions"] + item["deletions"] >= t["large_change_lines"] or item["changed_files"] >= t["large_change_files"],
            has_tests=any("/src/test/" in p or p.startswith("tests/") for p in paths),
            # Evidence only when it is for the commit under review.
            oversight_flag_on=cfg["labels"]["accountability"] in item["labels"],
            oversight_box=S.oversight_box(item["body"]),
            # Only pull requests opened since the template has the checkbox are expected to have it.
            oversight_box_expected=_at_or_after(item.get("created_at"),
                                                cfg.get("oversight_checkbox_since") or item.get("oversight_since")),
            fork_ci_ok=any(c["exists"] and c.get("conclusion") == "success" and c.get("for_this_head")
                           and not _no_jobs(c, paths) for c in item["fork_ci"]),
            fork_ci_stale=bool(item["fork_ci"]) and all(c["exists"] and c.get("for_this_head") is False for c in item["fork_ci"]),
            fork_ci_missing=[c for c in item["fork_ci"] if not c["exists"] and c.get("error") == "not found"],
            # A fork PR is linked as Personal CI, but Pulsar CI did not run there for its head, or it ran none of its
            # jobs: the link proves nothing.
            # Not while a push is fresh: the run may not have started yet.
            fork_ci_not_run=[c for c in item["fork_ci"] if c["exists"] and c["kind"] == "pull" and (c.get("runs") == 0 or _no_jobs(c, paths))
                             and S.days_since(item.get("last_commit_at") or item["created_at"]) * 24 >= t["fork_ci_grace_hours"]],
            not_validated=S.not_validated_locally([item["body"]] + [c["body"] for c in _said_on_pr(item)
                                                                    if c["author"] == item["author"]["login"]]),
        )
        if sig["change"] in ("pip", "docs"):
            # A proposal or a documentation change has no tests to describe.
            tpl = sig["template"]
            tpl["essentials_missing"] = [k for k in tpl["essentials_missing"] if k != "verification"]
            tpl["problems"] = [x for x in tpl["problems"] if "Verifying this change" not in x]
            tpl["followed"] = not tpl["essentials_missing"]
    else:
        sig["template"] = S.issue_template_check(item["body"], item["labels"])
    return sig


def skip_reason(item: dict) -> str | None:
    a = item["author"]
    if item["state"] != "OPEN":
        return "not open"
    if a["is_bot"]:
        return "bot author"
    if item["kind"] == "pr" and item.get("is_draft"):
        return "draft"
    # Nothing is decided on partial data: a failed lookup must not turn into a label or a comment.
    if item.get("incomplete"):
        return "could not be read completely: " + "; ".join(item["incomplete"])
    if a["is_committer"] and item["kind"] == "issue":
        return "author is a committer"
    return None


def rank_only(item: dict) -> bool:
    """A committer's pull request: it gets a priority label and nothing else. No gate, no requests, no comment."""
    return item["kind"] == "pr" and bool(item["author"]["is_committer"])


def _contested(sig: dict) -> list[dict]:
    return [o for o in sig.get("ownership", []) if o["kind"] in ("author-has-pr", "author-willing")]


def _at_or_after(when, since) -> bool:
    try:
        a, b = S.parse_time(when), S.parse_time(since)
    except ValueError:
        return False
    if not a or not b:
        return False
    # A time without a zone (a plain date in the configuration) is UTC.
    return a.replace(tzinfo=a.tzinfo or timezone.utc) >= b.replace(tzinfo=b.tzinfo or timezone.utc)


def _privileged(item: dict) -> bool:
    """The issue-ownership rules are not enforced for this author: a committer with write access, or a login in
    `bypass_users` of .asf.yaml on the default branch."""
    return bool(item["author"]["is_committer"] or item["author"].get("bypass_user"))


def questions(item: dict, sig: dict) -> list[str]:
    """What the judge is asked about this item. Empty: the judge is not called, the hard signals decide alone.

    A question is asked only when its answer can change the plan:
      ownership  the PR is for an issue that someone else said they would fix: was this PR agreed?
      effort     the author has no track record here: does the text show a person's own thought?
      oversight  the tool asked for a confirmation of human oversight earlier: did the author give one?
      usage      the author's text has wording that may describe their own deployment: does it?
      description  the template's sections are not there, but there is text: does it say why, what and how tested?
    Security is asked along with any of them, and never alone: the wording check covers the common cases.
    """
    if item["kind"] != "pr":
        return ["issue"]
    if skip_reason(item) or rank_only(item):
        return []
    out = []
    # Only where the issue's author or a committer said something that could be an agreement. Otherwise there is
    # nothing to read: the ticked box, or the reporter's own PR, stands.
    if not _privileged(item) and any(o["owner_engaged"] and o["kind"] == "author-willing" for o in _contested(sig)):
        out.append("ownership")
    # Effort can only lead to the reminder about oversight: not asked where that reminder would not be sent anyway.
    # A PIP or a documentation change is read in full by its reviewers anyway.
    if not sig["account"]["trusted"] and not sig["challenge"]["count"] and not sig["review"]["committer_approvals"] \
            and sig["change"] not in ("pip", "docs"):
        out.append("effort")
    # The tool, or a committer, asked the author to confirm oversight, and the author wrote something since.
    if "accountability" in ((item.get("previous") or {}).get("requests") or []) or sig["challenge"]["replied"] \
            or sig.get("oversight_flag_on"):
        out.append("oversight")
    if any(S.usage_hints(t) for t in author_texts(item)):
        out.append("usage")
    # The answer can only take a request away, so it is asked only where the form check would make one.
    tpl = sig["template"]
    if tpl["essentials_missing"] and tpl["readable"] and not sig["review"]["committer_approvals"] \
            and not sig["review"]["template_told"]:
        out.append("description")
    return out


# ---------------------------------------------------------------- lane and ranking


def _regression(item: dict) -> tuple[int, str | None]:
    """The PR fixes a regression that a merged PR caused. It ranks higher when its author is a committer or wrote
    the PR that caused the regression: the people best placed to fix it quickly and correctly."""
    blamed = item.get("regression_prs") or []
    if not blamed:
        return 0, None
    me = item["author"]["login"]
    refs = ", ".join(f"#{b['number']} by `{b['author']}`" for b in blamed)
    if item["author"]["is_committer"] or any(b["author"] == me for b in blamed):
        return 2, f"fixes a regression from {refs}: ranked higher"
    return 0, f"refers to a regression from {refs}; the author is neither its author nor a committer, so no boost"


def _approved(r: dict) -> bool:
    """A committer's approval stands: no request for changes waits for the author, and it is not only for an earlier head."""
    return bool(r["committer_approvals"]) and not r["changes_pending"] and not set(r["stale_approvals"]) >= set(r["committer_approvals"])


def _marked(item: dict) -> list[str]:
    """Release and importance labels that someone other than the PR's author put on it."""
    marked = sorted(x for x in item["labels"] if x.startswith("release/") or re.fullmatch(r"triage/[^/]+/important", x))
    by = {}
    for e in item.get("label_events") or []:
        if e["added"]:
            by[e["label"]] = e.get("actor")
    return [x for x in marked if by.get(x) != item["author"]["login"]]


def lane(item: dict, sig: dict, t: dict, open_requests: bool = False, hold: bool = False,
         maintainer: bool = False) -> tuple[str, list[str]]:
    """Whose turn it is, with the reasons. From hard signals only.

      pip                 a proposal document: it needs the dev@ discussion and vote, not a review rank
      needs-author        something only the author can fix is in the way
      ready-to-merge      approved by a committer on the current head, CI green, nothing open
      approved            approved by a committer, but something small is left: CI has not passed in full on the
                          head, the head changed after the approval, or conversations are unresolved
      needs-review        a committer has looked at it before; it waits for the next look (also after the author
                          responded to requested changes)
      needs-first-review  no committer has looked at it yet
      needs-maintainer    the tool proposes something that a maintainer has to decide
    """
    r, ci = sig["review"], sig["ci"]
    if maintainer:
        return "needs-maintainer", ["a maintainer's decision is due (see the proposal)"]
    if sig["change"] == "pip":
        # Where the document itself stands is still worth a line.
        _, why = lane(item, {**sig, "change": "docs"}, t, open_requests, hold)
        return "pip", ["a PIP document: decided by the dev@ discussion and vote"] + why
    why = []
    if item.get("mergeable") == "CONFLICTING":
        why.append("merge conflict")
    if r["changes_pending"]:
        why.append("changes requested by " + ", ".join(f"`{a}`" for a in r["changes_pending"]))
    if ci == "failing":
        failed = S.real_failures(item, tuple(t["ci_flaky_checks"]), tuple(t["ci_gate_checks"]))
        why.append("CI fails: " + ", ".join(T.code(n) for n in failed[:3]) if failed else "CI fails")
    approved = bool(r["committer_approvals"]) and not r["changes_requested"]
    # Once a committer approved, a leftover thread is not what holds the PR up.
    if sig["unanswered"]["count"] and not approved:
        why.append(f"{sig['unanswered']['count']} review thread(s) without an answer")
    if r["question_by"] and not approved:
        why.append("a question by " + ", ".join(f"`{a}`" for a in r["question_by"]) + " is unanswered")
    if hold:
        why.append("a committer's question about automated contributions is unanswered" if sig["challenge"]["count"]
                   else "the author has not confirmed their oversight of the change")
    if open_requests:
        why.append("open triage requests")
    if why:
        if r["committer_approvals"]:
            why.append("approved by " + ", ".join(f"`{a}`" for a in r["committer_approvals"]))
        return "needs-author", why
    if r["changes_answered"]:
        return "needs-review", ["changes were requested by " + ", ".join(f"`{a}`" for a in r["changes_answered"])
                                + "; the author has responded since"]
    if r["committer_approvals"]:
        who = "approved by " + ", ".join(f"`{a}`" for a in r["committer_approvals"])
        left = []
        if r["stale_approvals"] and set(r["stale_approvals"]) >= set(r["committer_approvals"]):
            left.append("the head changed after the approval: needs a recheck")
        if r["unresolved"]:
            left.append(f"{r['unresolved']} unresolved conversation(s)")
        if ci != "green" and item.get("merge_state") != "CLEAN":
            left.append({"partial": "CI has not run in full on the head", "pending": "CI is running",
                         "cancelled": "a CI run was cancelled: rerun it",
                         "not-run": "CI was stopped before the tests: once the PR has the required reviews or the "
                                    "ready-to-test label, rerun it",
                         "flaky": "only the flaky-test suite fails: rerun it"}.get(ci, "no CI result on the head"))
        if not left:
            return "ready-to-merge", [who, "CI green"]
        return "approved", [who] + left
    if r["reviewed_by_committer"]:
        return "needs-review", ["a committer has commented; waits for the next review"]
    return "needs-first-review", [f"no committer review yet, open for {int(S.days_since(item['created_at']))} days"]


def score(item: dict, sig: dict, v: dict, the_lane: str, t: dict, penalties: list[tuple[int, str]] = ()) -> tuple[int, list[str]]:
    """The ranking score and what it is made of. Each point is a separate piece of evidence."""
    a = item["author"]
    pts: list[tuple[int, str]] = []
    if a["is_committer"]:
        pts.append((1, "committer"))
    elif sig["account"]["trusted"]:
        pts.append((1, sig["account"]["trusted_why"]))
    issues = item.get("linked_issues", [])
    # By the PR's own title when it has a type; the linked issue decides only for a title without one.
    typed = re.match(r"\s*\[(\w+)\]", item["title"])
    if (typed.group(1).lower() == "fix") if typed else any(
            "type/bug" in i["labels"] or re.match(r"\s*\[bug\]", i["title"], re.I) for i in issues):
        pts.append((1, "bug fix"))
    boost, _ = _regression(item)
    if boost:
        pts.append((boost, "regression fix by the person placed to fix it"))
    marked = _marked(item)
    if marked:
        pts.append((2, "marked by a maintainer: " + ", ".join(marked[:3])))
    elif item.get("milestone"):
        pts.append((1, f"milestone {item['milestone']}"))
    # A contributor who reported the problem is likely a user who ran into it. A committer files issues as notes.
    if any(o["kind"] == "own" for o in sig["ownership"]) and not a["is_committer"]:
        pts.append((2, "fixes an issue the author reported"))
    if v["real_user"] == "strong":
        pts.append((2, "the author describes their own deployment"))
    approved = _approved(sig["review"])
    if approved:
        pts.append((1, "approved by a committer"))
    if the_lane == "ready-to-merge":
        pts.append((1, "ready to merge"))
    elif the_lane == "needs-first-review" and S.days_since(item["created_at"]) >= t["first_review_wait_days"]:
        pts.append((1, f"waiting {int(S.days_since(item['created_at']))} days for a first review"))
    elif the_lane == "needs-author" and not approved:
        pts.append((-1, "waits for the author"))
    pts += list(penalties)
    total = sum(n for n, _ in pts)
    why = [f"{n:+d} {text}" for n, text in pts]
    # A change that touches only tests or documentation does not outrank product fixes.
    if sig["change"] in ("tests", "docs") or "type/flaky-tests" in item["labels"]:
        if total > 3:
            total = 3
            why.append("capped at medium: only tests or documentation change")
    return total, why


def _priority(points: int) -> str:
    return "high" if points >= 4 else "medium" if points >= 2 else "low"


# ---------------------------------------------------------------- the plan


def decide(item: dict, cfg: dict, verdict: dict | None = None, sig: dict | None = None) -> dict:
    kind = item["kind"]
    L, enforce, t = cfg["labels"], cfg["enforce"], cfg["thresholds"]
    sig = sig or compute_signals(item, cfg)
    v, _ = validate_verdict(kind, verdict)
    dropped: list[str] = []
    if kind == "pr":
        v, dropped = check_verdict(item, v)
    sure = kind == "pr" or v["confidence"] != "low"
    plan = {"kind": kind, "number": item["number"], "url": item["url"], "title": item["title"], "author": item["author"]["login"],
            "skip": skip_reason(item), "state": None, "flags": [], "value": [], "priority": None, "requests": [],
            "proposals": [], "notes": [], "labels_add": [], "labels_remove": [], "comment": None, "review": None,
            "close": False, "llm": verdict is not None, "verdict": v, "head_sha": item.get("head_sha"),
            "updated_at": item.get("updated_at"), "rank_only": False, "dismiss_reviews": [], "refresh_waiting": False,
            "lane": None, "lane_why": [], "why": [], "asked": []}
    if plan["skip"]:
        return plan
    if rank_only(item):
        _, note = _regression(item)
        if note:
            plan["notes"].append(note)
        plan["lane"], plan["lane_why"] = lane(item, sig, t)
        points, plan["why"] = score(item, sig, NEUTRAL["pr"], plan["lane"], t)
        plan.update(rank_only=True, llm=False, score=points, priority=None if plan["lane"] == "pip" else _priority(points))
        want = {L[f"priority_{plan['priority']}"]} if plan["priority"] else set()
        # Everything else of ours goes, including what an earlier run added while the permission was unreadable.
        mine = {L[k] for k in L if k != "need_info"}
        have = set(item["labels"])
        plan["labels_add"] = sorted(want - have)
        plan["labels_remove"] = sorted((have & mine) - want)
        plan["dismiss_reviews"] = list(item.get("bot_blocking_reviews") or [])
        return plan
    author = item["author"]["login"]
    prev = item.get("previous") or {}
    prev_codes = set(prev.get("requests", []))
    retriage = bool(item.get("retriage_requested", L["retriage"] in item["labels"]))
    account = sig["account"]
    requests, flags, proposals, notes = plan["requests"], plan["flags"], plan["proposals"], plan["notes"]
    silent = False  # nothing is said in public
    hold = False  # the author owes a committer an answer: not "passed", and nothing for the tool to add
    points = 0
    penalties: list[tuple[int, str]] = []
    if dropped:
        notes.append("the judge's claim had no matching quote and was ignored: " + ", ".join(dropped))

    can_block = item["author"]["is_committer"] is False

    # 1. Security: no public statement of any kind. A maintainer routes it (SECURITY.md).
    if sig["security_applies"] and (sig["security_wording"] or v["security_sensitive"]):
        silent = True
        proposals.append({"action": "maintainer", "private": True,
                          "reason": "reads like the report or the fix of a vulnerability that is not public: handle per "
                                    "SECURITY.md, do not discuss in public"})

    if kind == "pr":
        plan["asked"] = questions(item, sig) if verdict is not None else []
        r = sig["restricted"]
        review, ci = sig["review"], sig["ci"]
        approved = _approved(review)
        # 2. CI and .asf.yaml are changed only by committers.
        if (r["ci"] or r["asf"]) and can_block:
            flags.append("restricted")
            requests.append({"code": "restricted-files", "files": r["ci"] + r["asf"]})
            proposals.append({"action": "request_changes", "reason": "changes " + ", ".join(T.code(p) for p in r["ci"] + r["asf"])})
        if sig["scan_hits"]:
            if "restricted" not in flags:
                flags.append("restricted")
            hits = "; ".join(f"{h['rule']} in {T.code(h['path'])}" for h in sig["scan_hits"][:5])
            proposals.append({"action": "maintainer", "reason": f"high-risk shapes in the diff, look before approving CI: {hits}"})
        elif r["build"]:
            notes.append("changes build or script files: " + ", ".join(T.code(b["path"]) for b in r["build"][:6]))

        # 3. Issue ownership and overlapping work (CONTRIBUTING.md, AI coding agents, checks 2 and 3).
        issues = {i["number"]: i for i in item.get("linked_issues", [])}
        for o in sig["ownership"]:
            if o["kind"] == "own":
                if o["competing"]:
                    notes.append(f"issue #{o['issue']} is the author's own; other open PRs for it: "
                                 + ", ".join(f"#{n}" for n in o["competing"]))
            elif o["kind"] in ("author-has-pr", "author-willing") and _privileged(item):
                notes.append(f"issue #{o['issue']} belongs to @{o['issue_author']}; the ownership rule is not enforced for this author")
            elif o["kind"] in ("author-has-pr", "author-willing") and can_block:
                # The rule is not for privileged authors (above) and not for the issue's assignee (kind "free").
                owner = f"issue #{o['issue']} belongs to @{o['issue_author']} " \
                    + (f"(open PR #{o['other_pr']})" if o.get("other_pr") else "(willing to submit a PR)")
                # The way to hand an issue over is to untick the box or to have it assigned. Words count as well, when
                # they are this issue's author's or a committer's, the judge quoted them and they are really there.
                # One issue's agreement does not cover another issue.
                # Where the reporter has their own PR open, that PR is their answer.
                # The reporter approved this PR: that is their answer as well, and it needs no words to quote. A
                # committer's approval is different: that reviewer may not have noticed whose issue it is.
                if o["kind"] == "author-willing" and any(
                        r["author"] == o["issue_author"] and r.get("state") == "APPROVED" and not r.get("is_bot")
                        for r in item.get("reviews", [])):
                    notes.append(f"issue #{o['issue']} has an owner, but @{o['issue_author']} approved this PR")
                    continue
                if o["owner_engaged"] and o["kind"] == "author-willing":
                    said = agreement_texts(item, issues[o["issue"]]) if o["issue"] in issues else []
                    if v["coordinated_with_issue_author"] and _quoted(v["agreement_quote"], said):
                        notes.append(f"issue #{o['issue']} has an owner, but the discussion shows this PR was agreed")
                        continue
                    # The owner spoke. The judge's word can lift the objection, with a quote; it can never be the
                    # reason for a public statement or a close. Without a quoted agreement a maintainer decides.
                    why = "the issue's author or a committer commented, and that was not read for an agreement" \
                        if verdict is None else \
                        "the judge saw an agreement, but quoted nothing that the issue's author or a committer wrote" \
                        if v["coordinated_with_issue_author"] else \
                        "the issue's author or a committer commented; the judge found no agreement in it"
                    proposals.append({"action": "maintainer", "reason": f"{owner}; {why}"})
                    continue
                flags.append("duplicate")
                code = "duplicate-author-has-pr" if o["kind"] == "author-has-pr" else "duplicate-author-willing"
                requests.append({"code": code, "issue": o["issue"], "issue_author": o["issue_author"], "other_pr": o.get("other_pr")})
                proposals.append({"action": "close", "reason": owner})
            elif o["kind"] == "earlier-pr" and not account["trusted"]:
                # A second PR for the same issue from an author without a track record here: a duplicate.
                flags.append("duplicate")
                requests.append({"code": "duplicate-earlier-pr", "issue": o["issue"], "other_pr": o["other_pr"],
                                 "other_author": o.get("other_author")})
                proposals.append({"action": "close", "reason": f"#{o['other_pr']} was opened earlier for issue #{o['issue']}"})

        # 4. A human is in the loop and is accountable.
        reviewed = any(r.get("is_committer") and r.get("state") in ("APPROVED", "CHANGES_REQUESTED") for r in item.get("reviews", []))
        reasons = list(account["reasons"])
        if sig["fork_ci_missing"] and not sig["fork_ci_ok"]:
            requests.append({"code": "fork-ci-missing", "url": sig["fork_ci_missing"][0]["url"]})
            reasons.append("the description links a Personal CI run that does not exist")
        soft = []
        if v["low_effort"] == "strong":
            soft.append("the description and the replies do not show that a person reviewed the change")
        # The template's confirmation checkbox, on pull requests opened since the template has it. Not ticked or
        # taken out: the template was ignored. Alone it is only asked for (step 5); next to other signals it is one
        # more reason for the reminder. A ticked box takes nothing away: once asked, the author answers in words.
        box = sig["oversight_box"]["state"] if sig["oversight_box_expected"] and can_block \
            and not item["author"].get("bypass_user") else "ticked"
        box_reason = {"missing": "the **Human oversight** confirmation of the pull request template is not in the description",
                      "unticked": "the **Human oversight** confirmation in the description is not ticked"}.get(box)
        asked = sig["challenge"]
        if asked["count"]:
            # A committer already said it, in their own words: the tool does not repeat it. The flag makes it findable.
            who = ", ".join(f"`{a}`" for a in asked["by"])
            if asked["replied"] and (v["confirmed_oversight"] or (verdict is None and not reasons)):
                notes.append(f"{who} asked the author about automated contributions or the community rules; the author "
                             + ("confirmed their oversight" if v["confirmed_oversight"] else "replied (the reply was not judged)"))
            elif asked["replied"] and verdict is None:
                # The account rules trip and nobody read the reply: the flag stays until a confirmation is read.
                flags.append("accountability")
                hold = True
                notes.append(f"{who} asked the author about automated contributions or the community rules; the author "
                             "replied (the reply was not judged), and the account signals stand: " + "; ".join(reasons))
            elif asked["replied"]:
                flags.append("accountability")
                hold = True
                notes.append(f"{who} asked the author about automated contributions or the community rules; the author "
                             "wrote since, but did not answer that")
                penalties.append((-2, "a committer's question about automation is unanswered"))
            else:
                flags.append("accountability")
                hold = True
                notes.append(f"{who} asked the author about automated contributions or the community rules; no reply yet")
                penalties.append((-2, "a committer's question about automation is unanswered"))
        elif soft and not reasons and not account["trusted"] and (approved or reviewed):
            # Only the judge's impression, and a committer read the change and approved it or asked for changes:
            # the reminder would add nothing. The account rules are different: when they trip, the policy is
            # pointed out whoever reviewed, and the flag stays until the author confirms their oversight.
            notes.append(f"soft accountability signals, but a committer {'approved the change' if approved else 'is reviewing the change'}: "
                         + "; ".join(soft))
        elif (reasons or soft) and not account["trusted"]:
            answered = v["confirmed_oversight"] and "accountability" in prev_codes
            if answered:
                notes.append("the author answered the accountability reminder in their own words")
            else:
                flags.append("accountability")
                requests.append({"code": "accountability", "reasons": reasons + soft + ([box_reason] if box_reason else [])})
                penalties.append((-2, "accountability reminder open"))
        elif soft:
            notes.append("soft accountability signals on a trusted author: " + "; ".join(soft))
        # Once flagged, the flag stays until the author confirms their oversight (or a maintainer takes the label
        # off): merged pull requests since then, however valuable, are not that confirmation.
        if "accountability" not in flags and L["accountability"] in item["labels"] and not v["confirmed_oversight"] \
                and not item["author"].get("bypass_user"):
            flags.append("accountability")
            hold = True  # still waiting for the author: their reply is what brings the item back
            notes.append("flagged earlier for human oversight, and the author has not confirmed it since")
            penalties.append((-2, "accountability reminder open"))
        if item.get("accountability_lifted") and "accountability" in flags:
            flags.remove("accountability")
            requests[:] = [r for r in requests if r["code"] != "accountability"]
            penalties[:] = [p for p in penalties if p[1] != "accountability reminder open"]
            notes.append("a maintainer took the oversight flag off: it is not put back")

        # 5. Template and title. Once a committer has approved, the description served its purpose.
        # The form check finds the template's sections. Where they are not there, the judge reads the description:
        # what it finds covered is not asked for, whatever the form. It can only take a request away.
        tpl = sig["template"]
        found = [k for k in tpl["essentials_missing"] if k in v["description_covers"]]
        missing = [k for k in tpl["essentials_missing"] if k not in found]
        if missing and review["template_told"]:
            notes.append("a committer already told the author about the description: " + "; ".join(tpl["problems"]))
        elif missing and not approved:
            requests.append({"code": "template", "missing": missing, "details": tpl["details"],
                             "not_picked": tpl["verifying_not_picked"] and tpl["verifying"] == "ok"})
            penalties.append((-1, "template not followed"))
        elif tpl["problems"]:
            notes.append("template details: " + "; ".join(tpl["problems"]))
        if found:
            notes.append("the description does not have the template's section for " + ", ".join(found)
                         + ", but says it in its own way (the judge's reading)")
        # The confirmation checkbox alone: asked for, without the flag. Not next to the reminder, which asks for more.
        if box_reason and "accountability" not in flags and not asked["count"] and not approved:
            requests.append({"code": "oversight-box", "state": box})
        if sig["oversight_box"]["ai_disclosed"]:
            notes.append("the author says that AI tooling assisted on the change")
        if sig["title_problem"] and review["title_told"]:
            notes.append("a committer already told the author about the title: " + sig["title_problem"])
        elif sig["title_problem"]:
            requests.append({"code": "title", "problem": sig["title_problem"]})

        # 6. Review feedback: threads that wait for the author, counted from what the reviewers last said. Where a
        # reviewer's request for changes stands, the reviewer is already driving it: the tool adds nothing.
        un = sig["unanswered"]
        if un["count"] and (un["ignored_while_pushing"] or un["questions"]) and not approved and not review["changes_requested"] \
                and sig["change"] != "pip":
            requests.append({"code": "unanswered", "count": un["count"]})

        # 7. Testing. The author says the change was not built or tested locally: that is a prerequisite, whoever
        # the author is. Said once; not repeated after a committer said it, and not after an approval.
        if sig["not_validated"] and not approved:
            penalties.append((-1, "the author says the change was not built or tested locally"))
            if review["local_build_told"]:
                notes.append(f"the author wrote \"{sig['not_validated']}\"; a committer already asked for a local build and tests")
            else:
                notes.append(f"the author wrote \"{sig['not_validated']}\"")
                requests.append({"code": "local-validation"})

        # Personal CI. A linked fork PR on which nothing ran is said even after a committer pointed to Personal CI:
        # it is a new fact. Otherwise Personal CI is asked for only when the project's CI has not already shown the
        # result, and never after a committer approved.
        not_run = sig["fork_ci_not_run"] and not sig["fork_ci_ok"] and ci != "green"
        # GitHub deletes workflow runs after 90 days: for an older head, "no run" says nothing.
        if not_run and S.days_since(item.get("last_commit_at") or item["created_at"]) > t["fork_ci_run_retention_days"]:
            not_run = False
        if not_run and review["fork_ci_told"]:
            notes.append("the linked fork PR has no CI run for the current head; a committer already said so")
        elif not_run:
            c = sig["fork_ci_not_run"][0]
            requests.append({"code": "fork-ci-not-run", "url": c["url"], "for_this_head": bool(c.get("for_this_head")),
                             "no_jobs": bool(c.get("runs"))})
            penalties.append((-1, "the linked Personal CI did not run"))
        elif review["personal_ci_asked"]:
            notes.append("a committer already pointed the author to Personal CI"
                         + ("" if sig["fork_ci_ok"] or ci == "green" else "; there is no passing run for the current head yet"))
        elif not sig["fork_ci_ok"] and not account["trusted"] and not approved and ci not in ("green", "flaky"):
            why = None
            if sig["large"] and sig["fork_ci_stale"]:
                why = "The linked Personal CI run is for an earlier commit of this PR."
            elif sig["large"]:
                why = "This is a large change, and the project's CI has not passed on its current head."
            elif ci == "failing" and not item["fork_ci"]:
                why = "CI fails on the current head."
            if why:
                requests.append({"code": "personal-ci", "why": why})

        _, note = _regression(item)
        if note:
            notes.append(note)
    else:
        tpl = sig["template"]
        if v["is_support_question"] and sure:
            requests.append({"code": "support-question"})
        elif tpl["kind"] in ("bug", "enhancement") and tpl["missing"]:
            requests.append({"code": "need-info", "missing": [f"**{m}**" for m in tpl["missing"]]})
        elif tpl["kind"] == "bug":
            if not tpl["has_version"] or ("version" in v["needs_info"] and sure):
                requests.append({"code": "version"})
            extra = [x for x in v["needs_info"] if x != "version"]
            if extra and sure:
                names = {"environment": "**User environment**", "reproduction": "**Reproducing the issue**",
                         "logs": "**Error messages**", "expected_behavior": "**Issue Description** (expected and actual behaviour)"}
                requests.append({"code": "need-info", "missing": [names[x] for x in extra]})
        if account["reasons"] and v["low_effort"] == "strong" and sure:
            flags.append("accountability")
            requests.append({"code": "accountability", "reasons": account["reasons"]})
        if tpl["kind"] == "bug":
            points += 1
        if tpl["has_logs"]:
            points += 1
        if v["quality"] == "high":
            points += 1
        if v["quality"] == "low":
            points -= 1
        if account["trusted"]:
            points += 1
        if v["real_user"] == "strong":
            points += 2

    if v["real_user"] == "strong":
        plan["value"].append("from_user")

    # ------------------------------------------------------------ state and actions
    # Closed for this once already, and open again: someone reopened it. The tool does not close it a second time.
    closed_before = any(c.startswith("duplicate-") for c in prev_codes) and bool(prev.get("closed"))
    if closed_before:
        notes.append("the tool closed this pull request before and it was reopened; closing it again is a maintainer's call")
    closing = any(p["action"] == "close" for p in proposals) and enforce["close"] and not silent and not closed_before
    blocking = any(p["action"] == "request_changes" for p in proposals) and enforce["request_changes"] and not silent
    for p in proposals:
        p["enforced"] = (p["action"] == "close" and closing) or (p["action"] == "request_changes" and blocking)
    open_proposals = [p for p in proposals if not p["enforced"]]
    if silent:
        requests.clear()
        # Nothing is said or flagged, but an oversight flag that is already on is not taken off this way.
        flags[:] = [f for f in flags if f == "accountability" and L["accountability"] in item["labels"]]
        plan["value"].clear()
    if open_proposals:
        plan["state"] = "maintainer"
    elif requests or hold:
        plan["state"] = "waiting"
    else:
        plan["state"] = "passed"
    if kind == "pr":
        plan["lane"], plan["lane_why"] = lane(item, sig, t, open_requests=bool(requests), hold=hold, maintainer=bool(open_proposals))
        points, plan["why"] = score(item, sig, v, plan["lane"], t, penalties)
    plan["priority"] = None if silent or plan["lane"] == "pip" else _priority(points)
    plan["score"] = points

    codes = sorted({r["code"] for r in requests})
    new_codes = set(codes) - prev_codes
    still_blocked = bool(item.get("bot_blocking_reviews")) and "restricted-files" in codes
    if requests and not silent and (new_codes or retriage or not prev):
        body_state = {"head": (item.get("head_sha") or "")[:12], "requests": codes, "round": prev.get("round", 0) + 1}
        if closing:
            body_state["closed"] = True
        # A closing comment gives the reason for closing and nothing else: the rest no longer matters.
        said = [r for r in requests if r["code"].startswith("duplicate-")] if closing else requests
        # The marker records what was said: what a closing comment left out is still to be said after a reopening.
        body_state["requests"] = sorted({r["code"] for r in said})
        text = T.compose(author, kind, said, body_state, retriage=retriage and bool(prev), closing=closing,
                         awaiting_maintainer=bool(open_proposals) and not closing)
        # One blocking review is enough: while the bot's earlier one stands, news goes into a comment.
        if blocking and not still_blocked:
            plan["review"] = {"event": "REQUEST_CHANGES", "body": text}
        else:
            plan["comment"] = text
    elif requests and not silent:
        notes.append("the open requests were already posted; no new comment")
        # The comment was posted while blocking reviews were off, and they are on now: the review is still owed.
        if blocking and not still_blocked and "restricted-files" in codes:
            body_state = {"head": (item.get("head_sha") or "")[:12], "requests": codes, "round": prev.get("round", 0) + 1}
            plan["review"] = {"event": "REQUEST_CHANGES", "body": T.compose(
                author, kind, [r for r in requests if r["code"] == "restricted-files"], body_state)}
    # The author responded and the item still waits, with nothing new to say. Re-adding the label moves its date,
    # so that the item is looked at again only after the author's next response, not on every run.
    plan["refresh_waiting"] = plan["state"] == "waiting" and L["waiting"] in item["labels"] \
        and not plan.get("comment") and not plan.get("review")
    plan["close"] = closing
    # What an ownership decision rests on, to be checked again right before it is made public.
    plan["ownership_basis"] = [{"issue": o["issue"], "updated_at": o.get("issue_updated_at")} for o in sig.get("ownership", [])
                               if any(r.get("issue") == o["issue"] and r["code"].startswith("duplicate-") for r in requests)]
    # The bot's own blocking review goes once its reason is gone; it must not outlive the fix.
    if not still_blocked:
        plan["dismiss_reviews"] = list(item.get("bot_blocking_reviews") or [])

    # Labels: one state, the flags, the value. Everything else of ours is removed.
    want = {L[plan["state"]]} | {L[f] for f in flags} | {L[x] for x in plan["value"]}
    if plan["priority"]:
        want.add(L[f"priority_{plan['priority']}"])
    if kind == "issue" and any(r["code"] in ("need-info", "version") for r in requests):
        want.add(L["need_info"])
    # need-info is the project's own label: it is taken off only when this tool put it on.
    ours = {L[k] for k in L if k != "need_info" or item.get("need_info_by_bot")}
    have = set(item["labels"])
    plan["labels_add"] = sorted(want - have)
    plan["labels_remove"] = sorted((have & ours) - want)
    return plan
