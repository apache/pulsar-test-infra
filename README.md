# Apache Pulsar CI Tooling

This repository contains some custom GitHub Actions used in Apache Pulsar GitHub Actions workflows.

## GitHub Workflows in apache/pulsar using these actions

- [pulsar-ci.yaml](https://github.com/apache/pulsar/tree/master/.github/workflows/pulsar-ci.yaml)
- [pulsar-ci-flaky.yaml](https://github.com/apache/pulsar/tree/master/.github/workflows/pulsar-ci-flaky.yaml)
- [ci-pulsarbot.yaml](https://github.com/apache/pulsar/tree/master/.github/workflows/ci-pulsarbot.yaml)
- [ci-documentbot.yml](https://github.com/apache/pulsar/tree/master/.github/workflows/ci-documentbot.yml)
- [ci-go-functions.yaml](https://github.com/apache/pulsar/tree/master/.github/workflows/ci-go-functions.yaml)
- [ci-maven-cache-update.yaml](https://github.com/apache/pulsar/tree/master/.github/workflows/ci-maven-cache-update.yaml)

## Github Actions

These are actions that are used in the workflows above. All other actions in this repository are not actively used.

### Custom Actions

- [docbot](docbot/README.md)
- [pulsarbot](pulsarbot/README.md)

### Reusable workflows

- [triage.yaml](.github/workflows/triage.yaml): first-pass triage of pull requests and issues. See
  [Triage of pull requests and issues](#triage-of-pull-requests-and-issues) below.

### Forked GitHub Actions

- [gh-actions-artifact-client](gh-actions-artifact-client/README.md) forked from [lhotari/gh-actions-artifact-client](https://github.com/lhotari/gh-actions-artifact-client)
- [paths-filter](paths-filter/README.md) forked from [dorny/paths-filter](https://github.com/dorny/paths-filter)
- [action-junit-report](action-junit-report/README.md) forked from [mikepenz/action-junit-report](https://github.com/mikepenz/action-junit-report)

## Triage of pull requests and issues

The [triage.yaml](.github/workflows/triage.yaml) reusable workflow gives the pull requests and issues of a
repository a first pass before a maintainer looks at them. It is made for `apache/pulsar`, which calls it on a
schedule. It runs the [pulsar-triage skill](skills/pulsar-triage/SKILL.md) of this repository directly: the same
scripts that a maintainer can use in a conversation with an AI coding assistant.

### What it does

For each open pull request or issue that is new or that changed, the triage

- checks the community rules that can be checked from facts: a human is accountable for AI-assisted work
  ([ASF Generative Tooling guidance](https://www.apache.org/legal/generative-tooling.html)), who an issue belongs
  to and overlapping pull requests, the pull request description and title, testing before review (Personal CI),
  and that CI files and `.asf.yaml` are changed only by committers;
- ranks the item and says whose turn it is (the author, a reviewer, a maintainer);
- adds `triage/*` labels and at most one comment made from fixed texts, which tells the author what is missing.

Pull requests by committers are only ranked. The results of every run are in its job summary.

### How it stays safe

- Nothing from a pull request is checked out, built or run. Everything is read as text through the GitHub API.
- The scripts are taken from this repository at the commit of the workflow file, never from the caller.
- A run is a dry run unless the caller passes `apply: true`. The dry-run job never holds a token that can write.
- An LLM is asked only the questions that need reading (for example whether a description explains its
  motivation), through the ASF LLM gateway. It answers with a fixed set of fields and writes none of the text
  that is posted. What contributors wrote is given to it as data, and a claim needs a quote that the scripts
  find in the text. Without the `LLMAO_KEY` secret only the facts are used.
- Closing a pull request or requesting changes is only proposed to a maintainer, unless the caller turns on
  `enforce-close` or `enforce-request-changes`.

### Using the workflow

A repository calls the workflow from a small workflow of its own, on a schedule and with manual triggering; see
the [example caller workflow](skills/pulsar-triage/references/caller-workflow.yaml). The inputs are:

| Input | Default | Meaning |
|-------|---------|---------|
| `apply` | `false` | Write labels and comments. `false` is a dry run. |
| `pr`, `issue` | | Triage only this pull request or issue. |
| `limit` | `10` | At most this many pull requests and this many issues in one run. |
| `llm` | `true` | Ask the LLM judge. `false` uses the facts only. |
| `enforce-request-changes` | `false` | Submit "request changes" reviews instead of proposing them. |
| `enforce-close` | `false` | Close pull requests instead of proposing it. |
| `reset-state` | `false` | Drop what the previous run remembered and start again. |

A run remembers what it saw of each item in a workflow artifact, so that an item that did not change is not read
or judged again, and only one run per repository is in progress at a time.

### Using the skill

The skill is in [skills/pulsar-triage](skills/pulsar-triage). It needs `uv` and a GitHub token, and no checkout of
the repository it triages:

```bash
skills/pulsar-triage/scripts/triage.py list --prs                 # what needs triage
skills/pulsar-triage/scripts/triage.py run --pr 12345 --no-llm    # dry run of one pull request, facts only
python3 skills/pulsar-triage/scripts/test_triage.py               # the tests
```

- [SKILL.md](skills/pulsar-triage/SKILL.md): how to drive it, for an AI coding assistant or by hand.
- [design.md](skills/pulsar-triage/references/design.md): the rules, the labels, the state and the evaluations.
- [rules.md](skills/pulsar-triage/references/rules.md): the questions that the LLM judge is asked.
