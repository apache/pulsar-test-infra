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
"""The text the bot posts. Fixed templates filled with facts the scripts established.

Nothing the model writes is ever posted: a comment is built only from the request codes the rules produced and
from values read from GitHub (numbers, logins, file paths, URLs). That keeps a prompt-injected model from
putting words into the project's mouth.
"""

from __future__ import annotations

import json
import re

from .collect import MARKER
from .signals import ESSENTIALS

LINKS = {
    "personal_ci": "https://pulsar.apache.org/contribute/personal-ci/",
    "setup_building": "https://pulsar.apache.org/contribute/setup-building/",
    "semantic_title": "https://pulsar.apache.org/contribute/develop-semantic-title/",
    "ai_policy": "https://github.com/apache/pulsar/blob/master/AGENTS.md#licensing-and-provenance-read-first",
    "asf_ai_policy": "https://www.apache.org/legal/generative-tooling.html",
    "ai_agents": "https://github.com/apache/pulsar/blob/master/CONTRIBUTING.md#ai-coding-agents",
    "pr_template": "https://github.com/apache/pulsar/blob/master/.github/PULL_REQUEST_TEMPLATE.md",
    "discussions": "https://github.com/apache/pulsar/discussions/categories/q-a",
    "release_policy": "https://pulsar.apache.org/contribute/release-policy/#supported-versions",
}

# AGENTS.md, "Licensing and provenance". Quoted verbatim.
AI_POLICY_QUOTE = """> **A human is in the loop and is accountable.** Every pull request and every security report must be
> submitted by a human contributor who has reviewed and verified the change and takes responsibility
> for it. Fully autonomous agents (e.g. OpenClaw-style bots) opening PRs or filing reports on their own
> are not acceptable — the AI assists, the human is accountable."""

FOOTER = ("_This comment was written by an automated triage tool and may contain mistakes. It is not a rejection. "
          "A Pulsar maintainer, a real person, takes the next look once the points above are addressed. "
          "If you think the tool got it wrong, say so in a comment and a maintainer will check._")


def code(text) -> str:
    """Contributor-controlled text (a file path) as an inline code span that it cannot get out of: nothing in it
    can end the span, start a mention, a link or an HTML comment, or break the line."""
    return "`" + (re.sub(r"[`<>\x00-\x1f\x7f]", "", str(text))[:200] or " ") + "`"


def _files(paths: list[str]) -> str:
    shown = ", ".join(code(p) for p in paths[:6])
    return shown + (f" and {len(paths) - 6} more" if len(paths) > 6 else "")


def _bullets(items: list[str]) -> str:
    return "\n".join(f"- {x}" for x in items)


def render_request(r: dict) -> str:
    code = r["code"]
    if code == "restricted-files":
        return (f"**CI and repository configuration files.** This PR changes {_files(r['files'])}. GitHub Actions workflows "
                "and `.asf.yaml` are changed only by Pulsar committers. Please remove these changes from the PR and "
                "open an issue that describes the change you need, so that a committer can apply it.")
    if code == "duplicate-author-has-pr":
        return (f"**The issue's reporter has their own PR.** This PR is for #{r['issue']}, which @{r['issue_author']} "
                f"reported, and they have #{r['other_pr']} open for it. You are not the reporter of that issue and it is "
                "not assigned to you, so the reporter's fix takes precedence, whichever PR was opened first. Please "
                f"review and help with #{r['other_pr']} instead. "
                f"See [checks 2 and 3 for AI-assisted contributions]({LINKS['ai_agents']}).")
    if code == "duplicate-author-willing":
        return (f"**The issue is taken by its reporter.** This PR is for #{r['issue']}, which @{r['issue_author']} "
                "reported, ticking \"I'm willing to submit a PR!\". You are not the reporter of that issue and it is not "
                "assigned to you, so the fix is theirs to submit. Asking on the issue is the right first step, but "
                "please wait for the reporter's answer before opening a PR. "
                f"See [checks 2 and 3 for AI-assisted contributions]({LINKS['ai_agents']}).\n\n"
                f"@{r['issue_author']}: if you would rather hand this issue over, untick \"I'm willing to submit a PR!\" "
                f"in the description of #{r['issue']}, or ask a committer to assign the issue. This PR can then be "
                "picked up again.")
    if code == "duplicate-earlier-pr":
        return (f"**Duplicate work.** #{r['other_pr']} was opened for #{r['issue']} before this PR. Please review and help "
                "with that PR instead of opening a second one. If this PR takes a different approach on purpose, explain "
                f"the difference on #{r['other_pr']} and ask a maintainer to reopen this one.")
    if code == "accountability":
        why = ""
        if r.get("reasons"):
            why = ("This reminder is added automatically, and is not a judgement of you or of the change, because\n"
                   f"{_bullets(r['reasons'])}\n\n")
        return (f"**Human oversight.** Contributions must follow the [ASF Generative Tooling guidance]({LINKS['asf_ai_policy']}), "
                f"as [AGENTS.md]({LINKS['ai_policy']}) of this project puts it:\n\n{AI_POLICY_QUOTE}\n\n{why}"
                "Please confirm in a comment, in your own words, that you have reviewed and verified this change "
                "yourself, and describe how you tested it.")
    if code == "oversight-box":
        what = "is not ticked" if r["state"] == "unticked" else "is not in the description"
        return (f"**Human oversight.** The confirmation in the **Human oversight** section of the "
                f"[pull request template]({LINKS['pr_template']}) {what}. Please {'tick it' if r['state'] == 'unticked' else 'add that section to the description and tick the confirmation'} "
                "once you have reviewed and verified the change yourself: \"I have reviewed and verified this change "
                "myself, I will answer the review feedback personally, and I take responsibility for the change.\" "
                f"See the [AI contribution policy]({LINKS['ai_policy']}).")
    if code == "fork-ci-missing":
        return (f"**Personal CI link.** The description refers to {r['url']}, which could not be found"
                f"{' (' + r['detail'] + ')' if r.get('detail') else ''}. Please link the pull request in your fork "
                f"where [Personal CI]({LINKS['personal_ci']}) ran for the current head of this PR.")
    if code == "fork-ci-not-run":
        what = "none of the build and test jobs of the `Pulsar CI` workflow have run" if r.get("no_jobs") \
            else "the `Pulsar CI` workflow has not run"
        # The link was matched as https://github.com/<author>/<repo>/pull/<number> before it got here.
        fork = r["url"].split("/pull/")[0]
        # Where some of it ran, it is enabled already.
        enable = "" if r.get("no_jobs") else (
            "At least the `Pulsar CI` workflow must be enabled in your fork:\n"
            f"- In the fork's [Actions settings]({fork}/settings/actions), choose \"Allow all actions and reusable workflows\".\n"
            f"- On the fork's [Pulsar CI workflow page]({fork}/actions/workflows/pulsar-ci.yaml), click \"Enable workflow\" "
            "if the button is there. If GitHub says that workflows are disabled in the fork, enable them there first.\n\n")
        return (f"**Personal CI did not run.** The description links {r['url']} for Personal CI, but {what} "
                f"there for {'the current head of this PR' if r.get('for_this_head') else 'the current head of this PR (the fork PR is at an earlier commit)'}.\n\n"
                f"{enable}"
                "The fork's `master` must also be in sync with `apache/pulsar`, so that the fork PR contains only your change. "
                "Then push the current head to the fork PR, or close and reopen the fork PR if it is already there, and wait "
                f"for the run to finish before asking for a review. The [Personal CI guide]({LINKS['personal_ci']}) has the details.")
    if code == "local-validation":
        return ("**Local build and tests.** This PR says that the change was not built, or that its tests were not run, "
                "locally. Being able to build and run the tests locally is a prerequisite for contributing a change "
                "like this one, so please get that working before the next review round. It is quick to set up: Gradle "
                "does not need to be installed separately; with a supported JDK installed, `./gradlew` bootstraps "
                f"everything. The [setup guide]({LINKS['setup_building']}) has the details.\n\n"
                f"Please also keep the [AI contribution policy]({LINKS['ai_policy']}) in mind. AI-assisted contributions "
                "are welcome, but the project relies on the contributor to validate the change; reasoning about the code "
                "without running it is not validation. Once it builds, please run the affected tests and say in a "
                "comment what you ran.")
    if code == "personal-ci":
        return (f"**Testing.** {r['why']} Please build and run the affected tests locally, and run the full Pulsar CI in your "
                f"own fork with [Personal CI]({LINKS['personal_ci']}) before the review: it needs no approval from a "
                "maintainer and saves the project's CI resources. Add the link to the PR in your fork to the description.")
    if code == "template":
        missing = ["**Verifying this change** still lists all the alternatives of the template: keep the one that applies "
                   "and describe the tests" if k == "verification" and r.get("not_picked") else ESSENTIALS[k] for k in r["missing"]]
        return ("**PR description.** Reviewers need three things from the description: why the change is needed, what "
                f"was changed, and how it was tested. The [pull request template]({LINKS['pr_template']}) has a section "
                f"for each. The description doesn't say:\n{_bullets(missing)}"
                + (f"\n\nAlso: {'; '.join(r['details'])}." if r.get("details") else ""))
    if code == "title":
        return (f"**PR title.** The title doesn't follow the [semantic title guidelines]({LINKS['semantic_title']}): "
                f"{r['problem']}. The format is `[type][component] summary`.")
    if code == "unanswered":
        return (f"**Review feedback.** {r['count']} review thread(s) are waiting for your answer. Please reply to each "
                "thread individually; a summary comment does not replace the replies.")
    if code == "need-info":
        return ("**Missing information.** Please edit the issue and fill in these sections of the issue form:\n"
                f"{_bullets(r['missing'])}\n\nA maintainer can only investigate with enough detail to reproduce the problem.")
    if code == "version":
        return ("**Version.** Please add the exact Pulsar broker and client versions, and check that the problem "
                f"reproduces on a [supported version]({LINKS['release_policy']}).")
    if code == "support-question":
        return (f"**Question.** This reads like a usage question. [GitHub Discussions Q&A]({LINKS['discussions']}) "
                "or the users@pulsar.apache.org list are the places for those; issues are for bugs and enhancements.")
    raise ValueError(f"unknown request code {code}")


def marker(state: dict) -> str:
    return f"<!-- {MARKER} {json.dumps(state, separators=(',', ':'), sort_keys=True)} -->"


def compose(author: str, kind: str, requests: list[dict], state: dict, retriage: bool = False,
            closing: bool = False, awaiting_maintainer: bool = False) -> str:
    what = "pull request" if kind == "pr" else "issue"
    parts = [f"@{author} Thanks for the {what}. An automated first pass found the following:"]
    if retriage:
        parts = [f"@{author} A committer asked for this {what} to be triaged again. These points are still open:"]
    parts.append("\n\n".join(render_request(r) for r in requests))
    if closing:
        parts.append(f"Closing this {what} for the reason above. It can be reopened once that is sorted out.")
    elif awaiting_maintainer:
        parts.append(f"A maintainer will decide how to proceed with this {what}.")
    parts.append(FOOTER)
    parts.append(marker(state))
    return "\n\n".join(parts)
