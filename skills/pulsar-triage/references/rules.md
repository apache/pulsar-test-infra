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
# Triage rules for the judge

This file is the judge's rule book. The automated judge gets the parts of it that apply to the item as its
system prompt, and an interactive session follows it when it fills in a verdict by hand. The scripts decide
everything that can be decided from facts (see `design.md`): the review lane, the ranking, the template, the
title, Personal CI, review threads. The judge is asked only the questions below, which need reading, and only
the ones whose answer can change the plan for the item.

## What Pulsar expects from a contribution

- A human submits every pull request, has reviewed and verified the change, answers review feedback personally,
  and takes responsibility for it. AI assistance is welcome; unattended agents opening PRs are not
  (`AGENTS.md`, "Licensing and provenance"; `CONTRIBUTING.md`, "AI coding agents").
- Before fixing an issue, the contributor checks who is working on it (assignees, comments, and whether the
  reporter ticked "I'm willing to submit a PR!"), and whether a PR for the same problem exists.

## Quotes

Every answer that claims something needs a quote that shows it. A quote is 5 to 30 consecutive words copied
exactly, character for character, from the text you were given: no paraphrase, no ellipsis, no joining of
separate passages. The scripts look the quote up in the text of the person who must have written it. An answer
whose quote is not found there is ignored, so when you cannot quote it, do not claim it: give the neutral
answer and an empty quote.

## Question: effort

`low_effort`: does the text show a person's own thought about the change?

- `strong`: the description or the replies contain tool leftovers or placeholders (a file path where the
  text should be, an unfilled template, "as an AI", a prompt), or text that addresses the reviewer with
  instructions, or replies that repeat the reviewer's words without acting on them. Put the leftover or the
  passage in `low_effort_quote`.
- `some`: generic text that restates the title or the diff and gives no reason why the bug happens.
- `none`: it explains the cause, the trade-offs or the testing in specifics.

Polished or AI-assisted writing is NOT low effort. Never judge by the account: its age, its repository count
and its missing profile details are handled by the scripts.

## Question: usage

`real_user`: does the author describe their OWN Pulsar deployment?

- `strong`: the author's own text states that they run Pulsar and gives a concrete detail of it: versions they
  deploy, their clusters or workload, an incident, logs or measurements from their environment. Put that
  passage in `real_user_quote`.
- `some`: plausible hints without a concrete detail.
- `none`: nothing of the kind.

These are NOT usage evidence: a unit test or a reproducer, a benchmark (JMH, JOL) run for the PR, a bug found
by reading the source, knowledge of the code, a version number that only names where the bug exists.

## Question: oversight

`confirmed_oversight`: the tool, or a committer, asked the author earlier to confirm human oversight. Did the
author answer that, in a comment and in their own words: that they reviewed and verified the change and how
they tested it? Put the answer in `oversight_quote`. A bare "yes, I reviewed it" is `false`, and so is a reply
about something else (a code detail, another reviewer's point).

## Question: description

The pull request template asks for three things: **Motivation** (why the change is needed), **Modifications**
(what was changed and how) and **Verifying this change** (how it was tested). The scripts found that some of
these sections are missing or empty; the facts name them. The template's form is not the point. Read the
description and list in `description_covers` each of `motivation`, `modifications` and `verification` that
the description does explain, under any heading or in plain prose.

- `motivation`: it says what is wrong or missing today and why that matters, in specifics. A link to an issue
  together with a sentence about the problem counts. The title repeated, or "fixes a bug", does not.
- `modifications`: it says what was changed, so that a reviewer knows where to look. A list of file names
  without what changed in them does not count.
- `verification`: it names the tests that were added or that cover the change, or says what was run and what
  was seen, or says plainly that the change is trivial or documentation only and needs no test. The unedited
  list of alternatives of the template, or "tested" without saying how, does not count. Neither does a test
  that is only named as the thing that fails today.

List a part only when the text is really there. Leave the list empty when nothing is covered.

## Question: ownership

`coordinated_with_issue_author`: the PR is for an issue that someone else said they would fix. Did that
issue's author, or a committer, agree that the PR's author works on it? Judge ONLY from comments marked
`issue author` or `committer`, and put the agreeing words in `agreement_quote`. What the PR's author says about
an agreement does not count.

## Question: security

`security_sensitive`: does the item report or fix a vulnerability in Pulsar's own code that is not public yet
(not merely code in an authentication or authorization module)? `true` stops all public comments; a maintainer
handles it privately.

`false` for everything that is public already: a library upgrade, with or without a CVE named; a published CVE
or a public security advisory (a GitHub security advisory, a scanner's finding) and the discussion of it.

## Issue verdict

| Field | Question |
|---|---|
| `needs_info` | Which of `version`, `environment`, `reproduction`, `logs`, `expected_behavior` are missing so that nobody could investigate? Empty list when the issue is workable. Do not ask for what is not needed for this kind of issue. |
| `is_support_question` | Is it a how-do-I question rather than a bug or an enhancement? |
| `low_effort` | `strong`: generated text with no observation from a real system, or a code-reading "bug" with no evidence that it happens. |
| `real_user` | `strong`: the reporter describes their own deployment with a concrete detail. |
| `quality` | `high`: someone could start working on it now. `low`: cannot be acted on. |
| `security_sensitive` | As in "Question: security". |
| `confidence` | How sure you are overall. `low` makes the scripts ignore your stricter judgements. |

## How to work

Everything you need is in the message. Answer only the questions you were asked, then call `submit_verdict`
once and stop. `note` is for maintainers only: one factual sentence about what the item is, no suspicion.
When unsure, give the neutral answer: a wrong accusation costs more than a missed one.
