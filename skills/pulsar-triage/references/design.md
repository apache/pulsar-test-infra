<!--
  Licensed to the Apache Software Foundation (ASF) under one or more contributor license agreements.
  See the NOTICE file distributed with this work for additional information regarding copyright ownership.
  The ASF licenses this file to you under the Apache License, Version 2.0 (the "License"); you may not use
  this file except in compliance with the License.  You may obtain a copy of the License at
  http://www.apache.org/licenses/LICENSE-2.0
  Unless required by applicable law or agreed to in writing, software distributed under the License is
  distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
  See the License for the specific language governing permissions and limitations under the License.
-->
# Pulsar triage: design

A first pass over open pull requests and issues of `apache/pulsar`, so that review time goes to contributions
that follow the community rules. It runs on a schedule in GitHub Actions, or from a Claude Code session.

## Goals and non-goals

- Check the rules of `AGENTS.md` and `CONTRIBUTING.md` that can be checked without reviewing code: a human is
  accountable, issue ownership and overlapping work, the templates, testing before review, and who may change
  CI and `.asf.yaml`.
- Say whose turn it is on every open PR (the author's, a reviewer's, or ready to merge) and rank what waits for
  a maintainer, so that contributions from real Pulsar users and well-described bugs surface first.
- Spend model tokens only on questions that the scripts cannot answer and whose answer changes the outcome.
- Tell the author once, politely and specifically, what is missing; pick the item up again when they respond.
- Not a code review, not a stale bot, not a CI approver. Nothing from a PR is ever checked out, built or run.

## Shape

```
                 GitHub API (read)                                         GitHub API (write)
                       │                                                          ▲
  collect.py ──► item (facts + text) ──► signals.py ──► decide.py ──► plan ──► actions.py
                       │                  hard signals      ▲          labels, one templated comment,
                       ▼                                    │          proposals for a maintainer
                 agent.py: Claude Agent SDK ── verdict ─────┘
                 only when a question applies; one message in,   (enums, booleans and quotes that
                 submit_verdict out                               decide.py checks against the text)
```

| Part | Does | Never does |
|---|---|---|
| `collect.py` | Three searches pick the items; one GraphQL query plus the file list per item | checks out code |
| `signals.py` | Pure functions: template, title, restricted files, diff tripwires, account, issue ownership, review state, CI coverage, unanswered threads, Personal CI links | uses the network or a model |
| `agent.py` | Asks the judge the questions that apply, in one message | gives the model a shell, files, the web, the token |
| `decide.py` | Turns signals and verdict into a plan | lets the verdict close or block by itself |
| `templates.py` | The fixed texts | posts anything the model wrote |
| `actions.py` | Applies a plan, gated by `enforce` and `--apply` | touches labels that are not the skill's |

### What the model is asked, and why that is safe

An evaluation on 50 open pull requests (see "Evaluation" below) showed that a judge that reads everything and
fills a long form costs a lot and changes little, and that a small model's unsupported booleans are wrong
often enough to matter. So the judge is narrow:

- **Gated.** `decide.questions()` lists the questions whose answer can change the plan for this item. With none,
  no model is called. Committers' PRs and drafts are never judged.

  | Question | Asked when | Answer |
  |---|---|---|
  | `effort` | the author has no track record here, no committer approved the PR and none challenged the author | `low_effort` + quote |
  | `usage` | the author's own text (description, own issue) has wording that may describe a deployment | `real_user` + quote |
  | `oversight` | the tool asked for the confirmation of human oversight earlier, or a committer asked about automated contributions and the author wrote since | `confirmed_oversight` + quote |
  | `ownership` | the PR is for someone else's issue whose reporter offered a PR, and the reporter or a committer said something that could be an agreement | `coordinated_with_issue_author` + quote |
  | (always, with any of the above) | | `security_sensitive` |

- **One message.** Everything those questions need (facts, title, description, the largest changed files, the
  author's comments, the issue and its discussion where ownership is asked) goes into one dossier, and the
  system prompt holds only the rule-book sections of the questions asked. The usual run is one model turn of
  2,000 to 5,000 input tokens that ends in `submit_verdict`. Only the ownership question has two read tools
  (`get_issue_discussion`, `get_pr_discussion`) and further turns to use them.
- **Quoted.** Every claim needs a quote of 5 to 30 consecutive words. `decide.check_verdict()` looks for it in
  the text of the person who must have written it: the author's own text for effort, usage and oversight; the
  issue reporter's or a committer's comments for an agreement. A claim without a matching quote is ignored and
  listed in the summary. A quote is only evidence that the words exist; it is never posted.

Prompt injection is handled by construction rather than by asking the model to resist it:

1. **No built-in tools, no settings from disk.** `tools=[]`, `setting_sources=[]`, `strict_mcp_config`. With
   permission mode `dontAsk` anything outside the allowlist is denied; `--permission-mode bypassPermissions` is
   available and changes nothing material, because there is nothing else to call.
2. **Tools serve one item's pre-collected data.** No tool takes a URL, a repository or a query; an issue number
   must be one of the contested issues.
3. **Contributor text is marked.** It is stripped of hidden and bidirectional characters, capped, and wrapped in
   a tag with a per-session random nonce that the text cannot close. Facts computed by the scripts are outside.
4. **The output is a closed vocabulary.** `submit_verdict` accepts enums, booleans and quotes. `note` is free
   text but goes only to the run summary for maintainers, never into a comment.
5. **The verdict has bounded power.** It cannot cause a close or a blocking review. A negative claim
   (`low_effort`) can at most add the reminder about human oversight. The claims that help an author
   (`real_user`, `confirmed_oversight`, an agreement) need words that are really there; an agreement needs them
   from the issue's reporter or a committer, so an author cannot write their own.
6. **Secrets stay out.** The GitHub token lives in the parent process and is blanked in the agent's
   environment. Each item gets a fresh session, so one item cannot influence another.

The worst a successful injection can do is flip soft fields of its own item, which at most earns it
`triage/passed` or `triage/from-user` on an item the hard rules did not object to. A maintainer still reviews it.

## Rules

Skipped without a label: bots, drafts, closed items, committers' issues, and items younger than an hour (an item
named with `--pr` or `--issue` is triaged whatever its age).

Nothing is decided on partial data. An item is skipped, and listed under "Not triaged: incomplete data" in the
summary, when the author's permission, their history or `bypass_users` cannot be read, when a linked issue cannot
be read, when the PR links more than 5 issues, or when it changes more files than were read (300). A GraphQL
response with errors fails the read instead of being used in part.

A committer's pull request (write permission on the repository) is **ranked only**: it gets a lane and a
`triage/priority-*` label from the hard signals and nothing else. None of the rules below apply to it, the judge
is not run on it, and no comment is posted. Once it has a priority label it is left alone; `triage/retriage`
ranks it again. Labels and a blocking review left by a run that took the committer for a contributor are
removed.

| # | Rule (source) | Hard signal | Model adds | Outcome |
|---|---|---|---|---|
| 1 | An undisclosed vulnerability is not discussed in public (`SECURITY.md`) | vulnerability wording, unless the item is about something public already: it names a published CVE or advisory, or it is a library upgrade | `security_sensitive` (ignored when the hard signal says it is public) | `needs-maintainer`, no comment, no other label. The flag does not apply to committers with write access |
| 2 | Only committers change CI and `.asf.yaml` | files under `.github/workflows`, `.github/actions`, `.asf.yaml` | | `restricted-files`, request to open an issue instead; **request changes** (proposal until enforced) |
| 2b | Malicious build or script changes | tripwires in added lines (download piped to a shell, secret exfiltration, `pull_request_target`, hidden unicode, process execution in build files, binaries) | | `restricted-files`, `needs-maintainer`; details only in the run summary |
| 3 | Issue ownership (`CONTRIBUTING.md`, AI coding agents, checks 2 and 3) | the PR is for an issue (of this repository) that someone else reported, ticking "I'm willing to submit a PR!", and the issue is younger than 30 days. Not enforced for committers with write access or for logins in `bypass_users` of `.asf.yaml` on the default branch (rules 3 to 3c), and not when the issue is assigned to the PR's author (the reporter may have forgotten to untick) | `coordinated_with_issue_author`, with a quote from the reporter or a committer; asked only when one of them said something on the issue or the PR that could be an agreement | `duplicate-work`, a comment that the PR's author is not the reporter, that the reporter ticked the box, and that the reporter can hand the issue over by unticking it or having it assigned; **close** when enforced, otherwise a proposal. A committer's approval of the PR changes nothing: the reviewer may not have noticed. The reporter's approval of the PR is their answer: valid, without the judge. Agreed (quoted): valid. The owner spoke and nobody read it: a proposal for a maintainer, nothing public |
| 3b | The reporter has their own PR | the issue's reporter has an open PR for it, opened before or after this one, with or without the ticked box | | `duplicate-work`, asked to help with the reporter's PR; **close** when enforced. No judge: the reporter's PR is their answer |
| 3c | Duplicate work | an earlier open PR by someone else that closes the same issue (a mention is not a claim), and the author has no track record here | | `duplicate-work`; **close** when enforced, otherwise a proposal. A known contributor's second PR is left to the reviewers |
| 3d | The reporter's own PR | PR author = issue author | | valid; other open PRs for the issue are listed in the summary; raises the rank |
| 4 | A human is accountable (`AGENTS.md`; dev@ thread on the open-PR limit) | almost no public activity on the profile (fewer than 5 public contributions in 12 months), or contributions to 30+ public repositories in 12 months; a Personal CI link that does not exist; the open-PR limit | `low_effort` with a quote (authors without a track record only); `confirmed_oversight` with a quote | `accountability`, a comment that links the ASF Generative Tooling guidance and quotes the policy, and a request to confirm. When the account rules trip, this is sent whoever reviewed or approved the PR (a reviewer may not have looked at the account), and the flag stays until the author confirms their oversight in their own words: no answer, an answer that does not confirm, and an answer that nobody read all leave it on. The comment is not repeated. Merged pull requests are not a confirmation: a flag that is on stays on whatever the author's record becomes, and an account over the repository-spread line needs 10 merged pull requests here, not 5, before the account rules stop applying to it. The judge's impression alone (`low_effort`) earns no reminder once a committer approved or asked for changes. When a committer already asked the author about bots or the rules, the tool says nothing itself: the PR waits with the flag until the author replies |
| 5 | PR description and title | form check: the **Motivation**, **Modifications** and **Verifying this change** sections are missing or empty, or the testing alternatives of the template are all still there (`###` or bold headings; no testing part is expected of a PIP or documentation change). Title: type and component against the lists and the pattern in `.github/workflows/ci-semantic-pull-request.yml` of the default branch (read as text, the action is not run; a built-in copy when the file cannot be read) | where the form check finds a part missing and the description has text, the judge reads it and lists the parts it does explain in any form; it can only take a request away | request for the parts that are still missing; other template details are a note; dropped once a committer approved |
| 5b | Human oversight checkbox | the confirmation line of the template's **Human oversight** section is not in the description or is not ticked, on a PR opened since the template has that line. Since when is found from the history of `.github/PULL_REQUEST_TEMPLATE.md` on the default branch (the time of the commit that brought the line in, plus `oversight_checkbox_grace_hours`), so the rule starts by itself when the template change is merged and stops when the line is taken out; `oversight_checkbox_since` in the configuration replaces the time found. Not for committers and `bypass_users` | none | alone: a request to tick it, without the flag; next to the signals of rule 4: one more reason in the reminder. A ticked box is never the confirmation "in the author's own words" that the reminder asks for. The AI-assistance box is a note only; dropped once a committer approved |
| 6 | Answer review feedback | open threads where a reviewer spoke last 3+ days ago, leaving out non-blocking remarks, threads whose reviewer approved later, and outdated threads without a question | | request, when a thread has a question or the author pushed past it; not while a reviewer's request for changes stands (the reviewer is driving it) and not after an approval |
| 7 | Test before review (Personal CI) | no verified fork run (exists, for the current head, a success and no failure) and: a large change (400+ lines or 15+ files) whose CI here is not green in full, or CI failing | | request; not for trusted authors, after a committer's approval, when only the flaky suite fails, or when a committer already pointed to Personal CI |
| 7b | The linked Personal CI really ran | the description links a PR in the author's fork, and the Pulsar CI workflow (`pulsar-ci.yaml`) did not run there, or finished without running a build or test job (checked through the API, two hours after the last push at the earliest). Other workflows do not count: Copilot's code review is a workflow run too. A run without jobs is fine for a documentation change | | request to fix the Personal CI setup; made even after an approval or after a committer pointed to Personal CI, because it is a new fact; not repeated once a committer said that it did not run |
| 7c | Build and test locally before review | the author writes, in the description or a comment, that the change was not built or its tests were not run locally ("no Gradle toolchain on this machine", "let CI be the judge", "based on static analysis") | | request in a maintainer's words: a local build is a prerequisite, `./gradlew` needs only a JDK, the setup guide, and the AI contribution policy; the author's words are not echoed; not after an approval or after a committer said it |
| 8 | Issue forms | required sections missing or `_No response_`; no version | `needs_info`, `is_support_question` | `need-info` (existing label), request |

### Lane: whose turn it is

Every PR, a committer's included, gets a lane from hard signals. It is shown in the run summary, which is
ordered by it; it is not a label, because it changes with every push and review.

| Lane | When |
|---|---|
| `pip` | the PR is a PIP document: decided on dev@, not ranked |
| `needs-author` | a merge conflict, a request for changes the author has not responded to, CI failing (other than only the flaky suite or the `Preconditions` stop), unanswered threads on the current code, a reviewer's question that closes the conversation, a committer's unanswered question about automated contributions, or open triage requests |
| `needs-review` | a committer has looked before, or the author responded to requested changes |
| `ready-to-merge` | approved by a committer on the current head, no open request for changes, no unresolved conversation, CI green in full on the head (or GitHub reports the merge state as clean) |
| `approved` | approved, but one step short: the head changed after the approval, conversations are unresolved, or CI has not passed in full (stopped at `Preconditions`, running, cancelled, flaky-only, too few checks) |
| `needs-first-review` | no committer has looked yet |
| `needs-maintainer` | the tool proposes something that a maintainer has to decide; listed first |

The summary lists ready-to-merge first, then approved, then first reviews and re-reviews as one queue by rank.
A check that ran more than once counts by its latest run. "Green in full" needs at least `ci_full_min_checks` checks: a `SUCCESS` roll-up of three checks means CI waits
for approval, not that the change is tested.
A failed `Preconditions` job (`ci_gate_checks`) means that CI has not run, not that it fails: the job stops a pull
request that has neither the `ready-to-test` label nor the required reviews, or that is stacked on another one.
That is so also when the label or the approvals came later, because the workflow does not restart by itself.

### Rank

`triage/priority-high|medium|low` from a score (high from 4, medium from 2), and each point is listed with its
reason in the summary: committer or track record +1, bug fix +1, regression fix +2, a maintainer's own mark
(`release/*`, `triage/*/important`) +2 or else a milestone +1, fixes an issue the author reported +2 (not for
a committer), the author describes their own deployment (quoted) +2, approved by a committer +1, ready to
merge +1, no first review after `first_review_wait_days` +1, waits for the author −1 (not when approved),
accountability open −2, template ignored −1. A bug fix is one by the PR's own `[fix]` title, and a regression
fix is one whose own description names the PR that caused it. An approval counts while no request for changes
waits for the author and it is not only for an earlier head; a release label that the author put on their own
PR is not a maintainer's mark. Test-only
and docs-only changes are capped at medium. `triage/from-user` is added with the quoted deployment.

Regression fix: the PR or its linked issue blames a merged pull request ("regression from #N", "caused by #N",
"introduced in #N", "since #N"). The +2 is given only when the PR author is a committer or wrote the PR that
caused the regression. Anyone else's regression fix is noted in the summary without a boost.

## Labels and the triage loop

| Label | Meaning |
|---|---|
| `triage/passed` | the quality gate passed |
| `triage/waiting-for-author` | a request was posted |
| `triage/needs-maintainer` | a person has to decide (a proposal, or a security or tripwire hit) |
| `triage/retriage` | set by a committer to get another round |
| `triage/accountability`, `triage/restricted-files`, `triage/duplicate-work` | flags |
| `triage/from-user`, `triage/priority-*` | value |

`triage/needs-maintainer` is an addition to the agreed set: staged rollout needs a state for "the bot proposes,
a person confirms".

Selection costs three searches per kind and run, however many items are open:

1. `label:triage/retriage`: a committer asked. The label counts only when a committer added it; otherwise it
   is taken off.
2. `label:triage/waiting-for-author` where the author commented, reviewed, pushed or edited the description
   after the label was added (read from the timeline in the same query). When the same requests are still
   open, no comment is repeated and the label is removed and added again: its date moves, so the item comes
   back after the author's next response and not on every run.
3. Open, non-draft, without a state label or a priority label: never triaged, and not a committer's PR that
   is already ranked.

`--limit` counts pull requests and issues separately, and ranking committers' PRs has its own count, so none
of them uses up another's budget.

A committer can also just remove the state label; the item is then untriaged again.

The bot leaves a hidden marker in its comment (`<!-- pulsar-triage:v1 {"requests":[…],"round":n} -->`). On
the next round it posts again only when there is a request the author has not been told about, or when a
committer asked for the round. The marker is read only from comments and reviews by the bot's own account
(`bot_logins` in the configuration, plus the account that runs the script), the last marker in the comment wins,
and a malformed one is ignored. File paths go into comments as code spans they cannot break out of, and free
text from a title is not echoed.

Before anything is written the item is read again: the plan is dropped when the item was closed, converted to
draft, got a new head, or changed in any other way (`updated_at`) since it was collected. Writes go in the order
comment, close, labels, so a failure half-way leaves the item without its new state label and the next run
picks it up; a failed write makes the run exit non-zero. A "request changes" review is tied to the head it was
made for, is not repeated while it stands, and is dismissed by the tool once the restricted changes are gone.

## Staged rollout

`enforce` in the configuration decides what an unattended run may do: `label` and `comment` are on,
`request_changes` and `close` are off. An action that is off is listed under "Waiting for a maintainer" in the
job summary and the item gets `triage/needs-maintainer`. Scheduled runs are dry runs until the repository
variable `TRIAGE_APPLY` is `true`. Suggested order: dry runs and reading summaries; `TRIAGE_APPLY`; then
`TRIAGE_ENFORCE_REQUEST_CHANGES`; `TRIAGE_ENFORCE_CLOSE` last.

## Workflow

`.github/workflows/triage.yaml` of `apache/pulsar-test-infra` is a reusable workflow (`workflow_call`), and the
skill lives in the same repository. It checks out only the skill directory, from its own repository at the
commit of the workflow file (`job.workflow_repository`, `job.workflow_sha`), so the scripts always match the
workflow and nothing is taken from the repository that is triaged. That repository is `github.repository` of
the caller.

The repository to triage has a small caller workflow, [caller-workflow.yaml](caller-workflow.yaml): every
hour and on manual dispatch (single PR or issue, limit, dry run by default). An hourly run with nothing new
costs a few searches and no model call, because an item with a triage label is read again only when its author
responds or a committer adds `triage/retriage`. That holds once runs apply their results: a scheduled dry run
labels nothing and would judge the same items every hour, so it uses hard signals only. It is not triggered by pull
request events and never uses `pull_request_target`. The caller turns its repository variables into inputs
(`apply`, `enforce-close`, `enforce-request-changes`), passes the `LLMAO_KEY` secret, and grants the token
permissions, which the called workflow can only narrow. The ref in its `uses:` line decides which version of the
rules and scripts runs: a branch follows every change, a commit SHA makes taking a new version a reviewed change.

The reusable workflow has two jobs with the same steps: `dry-run` narrows the token to read-only, and `apply`
(`issues: write`, `pull-requests: write`) runs only when applying. `scripts/ci_run.py` turns the inputs into
the command line. An input that is not what it should be fails the run instead of being dropped, so a mistyped
PR number cannot turn into a run over the whole queue. Without the judge the run uses `python3` and installs
nothing; with it, `uv` installs the pinned `claude-agent-sdk` (its transitive dependencies are not pinned).

In a GitHub Actions run the log and the job summary are public: the reason of a security proposal and the judge's
free-text note are left out there, and shown only in local runs.

The judge talks to the ASF LLM gateway (`https://llm.apache.org`, model `gemma4-26b`) with the key in the
`LLMAO_KEY` secret; without the secret the run uses the hard signals only. Open points with the gateway:

- Its terms say keys are personal and CI use is not documented. A script key for the project has to be
  requested from the gateway maintainers before the secret is set.
- Every prompt is logged there for about 90 days. The judge sends only public GitHub content: with `LLMAO_KEY`
  set it refuses to run on a private repository (`--repo`).
- The gateway serves small open-weight models. Two settings beyond the gateway's Claude Code page are needed
  for the tool loop to work with `gemma4-26b`: extended thinking is disabled (otherwise the model thinks for
  minutes before its first tool call) and tool search is off (`ENABLE_TOOL_SEARCH=false`, so the tools are in the
  prompt). If the judge fails or times out, the run degrades to hard signals for that item and says so in the
  summary; a verdict submitted before the failure is used. An item that would get `triage/passed` without the
  answer it needed is left unlabelled for the next run, and after three failures in a row the judge is not
  called again in that run.

## The backlog of issues

Issues opened before the triage was taken into use are not picked up as new. The rules for issues are made for
reports as they come in; old issues need rules of their own first (for example closing one that was reported for
a version that is no longer supported, with a request to reopen it when it still happens on a supported one).
The time is when `.github/workflows/triage.yaml` came to the default branch of the repository, found from the
file's history once and kept in the state; `issues_since` in the configuration replaces it. The run summary says
how many open issues without a triage label are left out and links the list. A committer brings one in with the
`triage/retriage` label, or by running the workflow with its number. Pull requests are picked up whatever their
age. When the time cannot be found out, a run picks up no new issues.

## Template changes proposed with this work

- `bug-report.yml`: a "Deployment and resources" field (deployment type, node counts, CPU and memory requests
  and limits, effective max heap and max direct memory, scale).
- `PULL_REQUEST_TEMPLATE.md`: a "Personal CI" section with the fork PR link, which the triage verifies, and a
  "Human oversight" section with a confirmation checkbox and an AI-assistance disclosure. The triage reads the
  confirmation checkbox on pull requests opened a day or more after the template change was merged.
- Not done: the enhancement form is fine as it is. A `needs-triage` label applied by the issue forms (Airflow's
  approach) is unnecessary here, since "no state label" already means untriaged.

## Compared with Apache Magpie and Airflow

Magpie's `pr-triage` (which Airflow uses) is run by a maintainer who confirms every action, and it covers CI
reruns, workflow approval, stale sweeps and draft conversion. This skill keeps its core ideas (decide in code,
the model only judges; contributor text is data; one templated comment with an AI footer and "not a rejection";
a marker for triaged state; skip committers and bots) and drops the rest. It differs in three ways: it can run
unattended, because its automatic actions are reversible and the irreversible ones are staged; it applies the
account rules the Pulsar community agreed on, which Magpie deliberately does not; and it checks issue ownership.

## State between runs

A run stores what it saw of each item in a JSON file (`triage_lib/state.py`), and the workflow keeps that file
between runs as an artifact with the ASF [stash](https://github.com/apache/infrastructure-actions/tree/main/stash)
actions. The next run skips an item whose `updatedAt` has not moved: it is not read, not judged and not counted in
the limit. The summary lists what the run looked at and only counts the unchanged items, with what still waits
for a maintainer on them. When an item did change but the judge would
be shown exactly the same text, the stored verdict is used instead of a new call.

- **A cache, not the truth.** What was said and done is on GitHub (labels, the marker in the tool's comment), and
  every rule against repeats reads it there. A missing, expired or damaged state costs only the work it would
  have saved. The `reset-state` input of a manual run drops it.
- **When an entry is not trusted:** the item's `updatedAt` moved; an issue it rests on changed since the state was
  saved (one search per run); the entry is older than its recheck time, which is 24 hours, or 3 hours while the
  item is a day old or its CI is running, for the rules that depend on the clock; the scripts, the rules or the
  configuration changed; the run has other settings (what is enforced, whether and with which model the judge
  is asked); the item could not be read completely; the judge did not answer or the plan was not carried out.
- **Verdicts** are reused only for the same prompt, never for the ownership question (it reads discussions
  through tools), and a verdict that says something against the item or its author is not stored at all.
- **Public.** Artifacts of a public repository can be read by anyone. The file holds what the run summary shows:
  no judge's notes, no reason of a withheld proposal, and no verdict for such an item.
- **Lookups about people** are kept for 24 hours: their history in the repository (merged and open pull
  requests, issues). Nobody's permission is stored, in either direction: write access is what makes someone a
  committer for the tool, and a stored "read" would keep a new committer out for a day. Before a comment, a
  review or a close rests on figures that came from the state, they are read again from GitHub and the plan is
  made again; stored figures are only good enough to find nothing.
- **The rule files of the default branch** (`.asf.yaml` for `bypass_users`, and the title workflow) are kept as
  text. A stored copy is used only when its git blob hash equals the one GitHub reports for the branch now, which
  one small request answers for both files. So a change is seen in the next run, and a copy that is stale or was
  put into the state by somebody is never used; no time limit is needed.
- **The profile figures behind the account rules** (public contributions and the number of repositories contributed
  to in 12 months) are the slow part of reading an item. They are kept for 30 days once an account is over the
  repository-spread line, because it stays over it for a long time, and for 24 hours otherwise, including a
  profile without public activity, which can change at any time. Only the figures are kept: no name, company or bio.
- **Cost of a run with nothing new:** 9 requests and about 1 GraphQL point for all the searches. Only the two
  searches that must tell whether the author acted after a label fetch the timeline.
- **Separate for dry runs and applied runs**, because a plan that was only shown has not been carried out.
- **Why not the repository's event feed:** it is delayed by up to several hours, holds 300 events at most, and
  says nothing of CI finishing. The searches the run makes anyway return each item's `updatedAt`, which is exact.

## Evaluation

The design was checked on a random sample of 50 open pull requests of `apache/pulsar` (11 December 2026, dry
run, `gemma4-26b` through the ASF gateway), graded PR by PR against the live state by independent reviewers.

| | First version | This version |
|---|---|---|
| Judge calls | 25 | 5 |
| Input tokens | 836,803 (33,500 per call) | 18,549 (3,700 per call) |
| Model turns | 135 | 5 |
| Comments that would be posted | 8 | 1 |
| `triage/from-user` | 9 | 2, each with a verified quote |

In the first version the judge read everything through tools and filled ten fields. Its answers changed the
gate on 2 of 25 PRs, both wrongly; `low_effort` was `none` and confidence `high` on all 25; and wrong booleans
(`untested`, `ignores_review_questions`) would have become public sentences. What the graders missed most was
not judgement at all: approvals, requested changes, merge conflicts and real CI coverage. Those are now hard
signals (the lane), and the judge is kept for the four questions above. A second grading round on the lanes
rated 35 of 50 PRs better than the first version, 13 the same and 2 worse; its findings (approvals on an
older head, unresolved conversations, superseded check runs, replies that do not answer a committer's
question) are in the rules above.

A third sample of 10 pull requests, after a review of the code by two models, was run with a local Claude login
and then through the gateway: the plans were the same, with 2 judge calls (8,300 input tokens through the
gateway). It showed two pointless requests, now gone: "Personal CI did not run" for a head older than GitHub's
retention of workflow runs, and the oversight reminder on a PR that two committers had been reviewing for weeks
(that second one was restored afterwards for the account rules: when they trip, the policy is pointed out anyway).
The review led to these rules: the judge's answer can lift an ownership objection but is never the reason for a
close or a public statement; ownership is enforced only on issues that GitHub links as closed by the PR, that are
open, and whose assignees and comments were read completely; anything the reporter or a committer wrote on the
issue after the PR's author asked there goes to a maintainer; a PR that the tool closed and someone reopened is
not closed again; the issue is read again right before an ownership decision is applied; items labelled
`triage/passed` or `triage/needs-maintainer` are looked at again after a push or an edited description; the judge
of an issue sees only the reporter's own words; and the workflow installs a pinned `uv` and the locked, hashed
dependencies of `triage.py.lock`.

After the state, the caches and the accountability changes, a second review by two models and a run on chosen
cases (the ownership, Personal CI, account-rule, bypass-user, PIP and issue cases behind these rules: 12 pull
requests and 3 issues, plus replays of #27923) gave the same plan locally and through the gateway for 14 of 15
items, with 9 judge calls (33,900 input tokens through the gateway); the one difference was a usage claim whose
quote did not match and was dropped. The replay showed that a code review naming the issue had been taken for a
hand-over, which is why hand-over wording is now matched narrowly.

The description question was tried on 17 descriptions: nine made from a committer's own pull requests (the
template's headings taken away, then the testing part, then everything but the motivation) and eight real ones
that the form check rejects. Locally and through the gateway the answers were the same for all 17, and as
expected for 8 of the 9 made-up ones (the ninth names a test run in its motivation). Of the eight real ones the
judge accepted six as they are and asked two for the testing part only. All 100 of that committer's latest pull
requests pass the form check, so nothing is asked about them. The gateway model was seen to send a field's
schema as its value and to leave fields out; since a refused call cannot be repaired in one turn, the schema no
longer enforces values (the scripts check them), and a field left out counts as the neutral answer.

A fresh sample of 25 other pull requests needed 4 judge calls (17,500 input tokens). All lanes of the
committers' PRs were rated right, and nothing that would have been posted was rated unfair. It brought the
first real ownership case (an approval does not change the ownership rule: the reviewer may not have noticed), and showed that PIP documents should get neither the effort question nor a request about
review threads.
