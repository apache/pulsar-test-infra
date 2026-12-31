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
"""Hard signals: pure functions over what GitHub returned. No network, no model.

Everything the bot may act on by itself is decided from these; the model only adds soft judgements on top
(see decide.py).
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

# Bidi controls, zero-width characters, line/paragraph separators, BOM and soft hyphen.
HIDDEN = re.compile("[‪-‮⁦-⁩​-‏  ﻿­]")


def sanitize(text, limit: int = 6000) -> str:
    """Contributor text made safe to hand to a model: hidden characters removed, length capped."""
    s = HIDDEN.sub("", str(text or "")).replace("\r\n", "\n")
    return s if len(s) <= limit else f"{s[:limit]}\n[... truncated, {len(s) - limit} more characters]"


def parse_time(iso: str | None) -> datetime | None:
    return datetime.fromisoformat(iso.replace("Z", "+00:00")) if iso else None


def days_since(iso: str | None, now: datetime | None = None) -> float:
    t = parse_time(iso)
    if t is None:
        return 0.0
    return ((now or datetime.now(timezone.utc)) - t).total_seconds() / 86400


# ---------------------------------------------------------------- title

# The title rules, as .github/workflows/ci-semantic-pull-request.yml of apache/pulsar has them. Used when that file
# cannot be read from the repository's default branch.
TITLE_RULES = {
    "types": ["cleanup", "feat", "fix", "improve", "refactor", "revert"],
    "scopes": ["admin", "bk", "broker", "build", "ci", "cli", "client", "doc", "fn", "io", "meta", "misc", "ml", "monitor",
               "offload", "proxy", "schema", "sec", "site", "storage", "test", "txn", "ws", "zk", "pip"],
    "pattern": r"^\[(\w*?)\](?:\[(.*?)\])?(?:\s*)(.*)$",
}


def parse_title_rules(workflow) -> dict | None:
    """The `types`, `scopes` and `headerPattern` inputs of the semantic pull request action, from the text of the
    workflow file. Only the text is read: the action is not run, and neither is anything else of the workflow.
    None when the file has no usable list of types."""
    lines = str(workflow or "").splitlines()

    def block(name):
        for n, line in enumerate(lines):
            m = re.match(rf"^(\s*){name}:\s*\|[-+]?\s*$", line)
            if m:
                out = []
                for entry in lines[n + 1:]:
                    if entry.strip() and len(entry) - len(entry.lstrip()) <= len(m.group(1)):
                        break
                    if re.fullmatch(r"[\w.-]{1,40}", entry.strip()):
                        out.append(entry.strip())
                return out[:200]
        return []

    types = block("types")
    if not types:
        return None
    rules = {"types": types, "scopes": block("scopes"), "pattern": TITLE_RULES["pattern"]}
    m = next((m for m in (re.match(r"^\s*headerPattern:\s*'(.{1,200})'\s*$", line) for line in lines) if m), None)
    if m:
        try:
            # type, scope, subject, as `headerPatternCorrespondence` of the Pulsar workflow orders them
            if re.compile(m.group(1).replace("''", "'")).groups == 3:
                rules["pattern"] = m.group(1).replace("''", "'")
        except re.error:
            pass
    return rules


def title_problem(title: str, rules: dict | None = None) -> str | None:
    """Why a title breaks the semantic-title rules, or None."""
    rules = rules or TITLE_RULES
    m = re.match(rules["pattern"], (title or "").strip()[:300])
    if not m:
        return "it does not start with `[type]`"
    type_, scope, subject = m.groups()
    if type_ not in rules["types"]:
        return f"`[{sanitize(type_, 30)}]` is not one of the types ({', '.join(f'`{t}`' for t in rules['types'])})" \
            if re.fullmatch(r"\w{1,30}", type_ or "") else "it does not start with `[type]`"
    if scope is not None and rules["scopes"] and any(x.strip() not in rules["scopes"] for x in scope.split(",")):
        # The scope is not echoed: it is free text. The valid ones are a fixed list.
        return "the second bracket is not one of the components (" + ", ".join(f"`{x}`" for x in rules["scopes"]) + ")"
    if not (subject or "").strip():
        return "the summary after the prefix is empty"
    return None


# ---------------------------------------------------------------- PR template


def strip_comments(s) -> str:
    return re.sub(r"<!--.*?-->", "", str(s or ""), flags=re.S)


def section(body, heading: str) -> str | None:
    """The text under a `### heading` or a bold `**heading**` line, without HTML comments; None when it is not there."""
    lines = str(body or "").replace("\r\n", "\n").split("\n")
    name = re.escape(heading)
    pat = re.compile(rf"^(?:#{{1,4}}\s*{name}\s*:?|\*\*\s*{name}\s*:?\s*\*\*\s*:?)\s*$", re.I)
    start = next((i for i, line in enumerate(lines) if pat.match(line.strip())), None)
    if start is None:
        return None
    first = lines[start].strip()
    if first.startswith("#"):
        # The section runs to the next heading of the same or a higher level; deeper headings belong to it.
        level = len(first) - len(first.lstrip("#"))
        stop = re.compile(rf"^#{{1,{level}}}\s+\S")
    else:
        stop = re.compile(r"^(?:#{1,4}\s+\S|\*\*[^*]+\*\*\s*:?\s*$)")
    end = next((i for i in range(start + 1, len(lines)) if stop.match(lines[i].strip())), len(lines))
    return strip_comments("\n".join(lines[start + 1:end])).strip()


# What a reviewer needs from a description, whatever its form. The rest of the template is detail.
ESSENTIALS = {
    "motivation": "why the change is needed (the **Motivation** section)",
    "modifications": "what was changed and how (the **Modifications** section)",
    "verification": "how the change was tested (the **Verifying this change** section)",
}
_ALTERNATIVES = ("trivial rework", "already covered by existing tests", "added tests and can be verified")


def pr_template_check(body) -> dict:
    """How the PR description follows .github/PULL_REQUEST_TEMPLATE.md, by its form."""
    b = str(body or "")

    def state(h):
        s = section(b, h)
        return "missing" if s is None else "empty" if len(re.sub(r"[\s*_-]", "", s)) < 15 else "ok"

    verifying = section(b, "Verifying this change")
    # Without the checkbox about CI and the template's own lines, is anything said?
    said = re.sub(r"(?im)^\s*[-*]\s*\[[ x]\]\s*Make sure that the change passes the CI checks\.?\s*$|\(Please pick either of the "
                  r"following options\)|\(or\)|\(example:\)", "", verifying or "")
    not_picked = bool(verifying) and all(x in verifying for x in _ALTERNATIVES)
    out = {
        "motivation": state("Motivation"),
        "modifications": state("Modifications"),
        "verifying": "missing" if verifying is None else "empty" if len(re.sub(r"[\s*_-]", "", said)) < 15 else "ok",
        # All three alternatives of the template are still there: the author did not pick one.
        "verifying_not_picked": not_picked,
        "checklist": "ok" if re.search(r"Does this pull request potentially affect", b, re.I) else "missing",
        "placeholder_left": bool(re.search(r"(Fixes|Main Issue|PIP):?\s*#xyz", strip_comments(b), re.I)),
    }
    essentials = [k for k in ("motivation", "modifications") if out[k] != "ok"]
    if out["verifying"] != "ok" or not_picked:
        essentials.append("verification")
    problems = []
    if out["motivation"] != "ok":
        problems.append(f"the **Motivation** section is {out['motivation']}")
    if out["modifications"] != "ok":
        problems.append(f"the **Modifications** section is {out['modifications']}")
    if out["verifying"] != "ok":
        problems.append(f"the **Verifying this change** section is {out['verifying']}")
    elif not_picked:
        problems.append("**Verifying this change** still lists all the template alternatives; "
                        "keep the one that applies and describe the tests")
    details = []
    if out["checklist"] == "missing":
        details.append("the **Does this pull request potentially affect** checklist was removed")
    if out["placeholder_left"]:
        details.append("the `#xyz` placeholders are still in the description")
    out["problems"] = problems + details
    out["details"] = details
    # The parts whose heading or content is missing. A description in another form can still cover them: that is
    # a question of reading, which the judge is asked (decide.questions).
    out["essentials_missing"] = essentials
    out["followed"] = not essentials
    return out


_OVERSIGHT_BOX = re.compile(r"(?im)^\s*[-*]\s*\[([ xX])\]\s*I have reviewed and verified this change\b")
_AI_BOX = re.compile(r"(?im)^\s*[-*]\s*\[([ xX])\]\s*AI tooling assisted on this change\b")


def has_oversight_box(template) -> bool:
    """Does this text (the pull request template) have the confirmation checkbox?"""
    return bool(_OVERSIGHT_BOX.search(strip_comments(str(template or ""))))


def oversight_box(body) -> dict:
    """The confirmation checkbox of the template's **Human oversight** section: "ticked", "unticked", or "missing"
    when the line is not in the description. `ai_disclosed` is information only, never held against the author."""
    b = strip_comments(str(body or ""))
    box, ai = _OVERSIGHT_BOX.search(b), _AI_BOX.search(b)
    return {"state": "missing" if not box else "ticked" if box.group(1) in "xX" else "unticked",
            "ai_disclosed": bool(ai and ai.group(1) in "xX")}


def referenced_issues(body, repo: str = "apache/pulsar") -> list[int]:
    """Issue numbers the PR says it fixes or belongs to."""
    pat = re.compile(
        rf"\b(?:fix(?:es|ed)?|clos(?:e|es|ed)|resolv(?:e|es|ed)|main issue)\s*:?\s*(?:https://github\.com/{re.escape(repo)}/issues/|#)(\d+)",
        re.I)
    return sorted({int(m.group(1)) for m in pat.finditer(strip_comments(body))})


def regression_refs(texts: list[str], exclude: set[int] | None = None, repo: str = "apache/pulsar") -> list[int]:
    """Numbers the text blames for a regression ("regression from #N", "caused by #N", "since #N", ...).

    Only candidates: collect.py keeps those that are merged pull requests. "Regression tests for #N" is not blame.
    """
    pat = re.compile(
        r"\b(?:regression(?!\s+tests?\b)|regressed|caused by|introduced (?:by|in|with)|broken? (?:by|in)|since)\b[^.\n]{0,80}?"
        rf"(?:#|https://github\.com/{re.escape(repo)}/pull/)(\d+)", re.I)
    found: list[int] = []
    for t in texts:
        for m in pat.finditer(strip_comments(t)):
            n = int(m.group(1))
            if n not in found and n not in (exclude or set()):
                found.append(n)
    return found[:3]


# ---------------------------------------------------------------- issue template


def willing_to_submit_pr(body) -> bool:
    """The issue author ticked "I'm willing to submit a PR!"."""
    # Not inside a code block or a quote: an example of a ticked box is not an offer.
    text = re.sub(r"```.*?```|~~~.*?~~~", "", strip_comments(body), flags=re.S)
    return bool(re.search(r"^\s{0,3}[-*]\s*\[[xX]\]\s*I'm willing to submit a PR!", text, re.M))


ISSUE_FORMS = {
    "bug": ["Search before reporting", "User environment", "Issue Description", "Reproducing the issue"],
    "enhancement": ["Search before reporting", "Motivation"],
}


def _empty(s: str | None, shortest: int = 10) -> bool:
    return not s or bool(re.fullmatch(r"_No response_", s.strip(), re.I)) or len(re.sub(r"\s", "", s)) < shortest


# A number after one of these is the version of something else.
_OTHER_VERSION = re.compile(
    r"\b(?:ubuntu|debian|centos|rhel|rocky|alpine|fedora|macos|mac os|windows|linux|kernel|java|jdk|jre|openjdk|temurin|"
    r"kubernetes|k8s|docker|helm|python|golang|go|node|bookkeeper|zookeeper)\s*(?:version\s*)?[:=]?\s*v?\d+(?:\.\d+)*", re.I)


def has_pulsar_version(env: str) -> bool:
    """A release, a branch or a commit, once the versions of the OS, the JDK and the like are set aside."""
    rest = _OTHER_VERSION.sub(" ", env or "")
    return bool(re.search(r"\b\d+\.\d+(\.\d+)?\b|\bmaster\b|\bbranch-\d|\b[0-9a-f]{7,40}\b", rest, re.I))


def issue_template_check(body, labels: list[str]) -> dict:
    """How an issue follows the issue form of its type."""
    if "type/bug" in labels:
        kind = "bug"
    elif "type/enhancement" in labels or "type/feature" in labels:
        kind = "enhancement"
    elif "type/flaky-tests" in labels:
        kind = "flaky-test"
    elif section(body, "User environment") is not None:
        kind = "bug"
    elif section(body, "Motivation") is not None:
        kind = "enhancement"
    else:
        kind = "unknown"
    required = ISSUE_FORMS.get(kind, [])
    missing = [h for h in required
               if section(body, h) is None or (h != "Search before reporting"
                                               and _empty(section(body, h), 3 if h == "User environment" else 10))]
    env = section(body, "User environment") or ""
    return {
        "kind": kind,
        "used_form": bool(required) and any(section(body, h) is not None for h in required),
        "missing": missing,
        "has_version": has_pulsar_version(env),
        "has_logs": not _empty(section(body, "Error messages")) or bool(re.search(r"```.{80,}?```", str(body or ""), re.S)),
        "willing_to_submit_pr": willing_to_submit_pr(body),
    }


# ---------------------------------------------------------------- restricted files and diff scan

RESTRICTED = [
    (re.compile(r"^\.github/(workflows|actions)/"), "ci"),
    (re.compile(r"^\.asf\.yaml$"), "asf"),
    (re.compile(r"^\.github/(dependabot\.yml|labeler\.yml|changes-filter\.yaml|CODEOWNERS)$"), "ci"),
]
BUILD = [
    (re.compile(r"(^|/)(build\.gradle(\.kts)?|settings\.gradle(\.kts)?|gradle\.properties|[^/]*\.gradle(\.kts)?|pom\.xml)$"), "build script"),
    (re.compile(r"(^|/)(gradlew(\.bat)?|mvnw(\.cmd)?)$|(^|/)gradle/wrapper/|(^|/)\.mvn/"), "build wrapper"),
    (re.compile(r"(^|/)build-logic/|(^|/)buildSrc/|(^|/)gradle/.*\.versions\.toml$"), "build logic"),
    (re.compile(r"\.(sh|bash|zsh|ps1|bat|cmd)$|^bin/|^build/"), "script"),
    (re.compile(r"(^|/)Dockerfile[^/]*$|(^|/)docker-compose[^/]*\.ya?ml$"), "container build"),
    (re.compile(r"(^|/)(package\.json|setup\.py|pyproject\.toml|go\.mod|requirements[^/]*\.txt)$"), "package manifest"),
]


def restricted_files(paths: list[str]) -> dict:
    """Files only committers change (CI, .asf.yaml), and build/script files that deserve a careful look."""
    out: dict = {"ci": [], "asf": [], "build": []}
    for p in paths:
        r = next((kind for pat, kind in RESTRICTED if pat.search(p)), None)
        if r:
            out[r].append(p)
            continue
        b = next((why for pat, why in BUILD if pat.search(p)), None)
        if b:
            out["build"].append({"path": p, "why": b})
    return out


# High-risk shapes in ADDED lines. A tripwire for a maintainer, never something to say in public.
RISK = [
    ("download piped to a shell", re.compile(r"\b(curl|wget|iwr|Invoke-WebRequest)\b[^\n|]*\|\s*(sudo\s+)?(ba|z|da)?sh\b", re.I)),
    ("reverse shell shape", re.compile(r"/dev/tcp/|\bnc\b[^\n]*\s-e\s|\bbash\s+-i\b|socat\b[^\n]*exec:", re.I)),
    ("decode-and-execute", re.compile(r"base64\s+(-d|--decode)[^\n]*\|\s*(ba)?sh|\beval\s*\(\s*(atob|Buffer\.from)|FromBase64String[^\n]*Invoke-Expression|\bIEX\b")),
    ("credential or key material access", re.compile(
        r"~/\.(ssh|aws|gnupg|docker/config|kube/config|netrc|npmrc|m2/settings|gradle/gradle\.properties)|\bid_(rsa|ed25519|ecdsa)\b|\.git-credentials|aws_secret_access_key", re.I)),
    ("crypto miner", re.compile(r"stratum\+tcp|\bxmrig\b|\bminerd\b|cryptonight", re.I)),
    ("CI secret exfiltration shape", re.compile(
        r"\$\{\{\s*secrets\.[^}]+\}\}[^\n]*\b(curl|wget|nc)\b|\bpull_request_target\b|ACTIONS_(RUNTIME|ID)_TOKEN|GITHUB_TOKEN[^\n]*\b(curl|wget|base64)\b", re.I)),
    ("hidden or bidirectional unicode", HIDDEN),
    ("persistence", re.compile(r"\bcrontab\b|\blaunchctl\b|LaunchAgents|systemctl\s+enable", re.I)),
    ("destructive command", re.compile(r"\brm\s+-rf\s+(/|~|\$HOME|\$\{?HOME)(\s|$)|\bmkfs\.|\bdd\s+if=[^\n]*of=/dev/", re.I)),
]
RISK_IN_BUILD = [
    ("runs a process in a build file", re.compile(
        r"\bRuntime\.getRuntime\(\)\.exec\b|\bnew\s+ProcessBuilder\b|\bexec\s*\{|commandLine\s*[(=]|<exec\b|exec-maven-plugin|maven-antrun-plugin")),
    ("downloads in a build file", re.compile(r"\b(curl|wget)\s+(-[a-zA-Z]+\s+)*https?://|new\s+URL\([^)]*\)\.(openStream|openConnection)")),
    ("new artifact repository", re.compile(r"maven\s*\{\s*url|<repository>|--extra-index-url|registry\s*=\s*https?:")),
    ("wrapper distribution URL", re.compile(r"distributionUrl\s*=|wrapperUrl\s*=")),
]
BINARY = re.compile(r"\.(jar|war|class|so|dylib|dll|exe|bin|node|wasm|pyc|zip|tar|tgz|gz|7z)$", re.I)


def scan_files(files: list[dict]) -> list[dict]:
    """High-risk hits in the added lines of the changed files: [{rule, path, text}]."""
    hits = []
    for f in files:
        path = f["path"]
        in_build = any(pat.search(path) for pat, _ in BUILD) or any(pat.search(path) for pat, _ in RESTRICTED)
        if BINARY.search(path) and f.get("status") != "removed":
            hits.append({"rule": "binary file added or changed", "path": path, "text": ""})
        for line in str(f.get("patch") or "").split("\n"):
            if not line.startswith("+") or line.startswith("+++"):
                continue
            for rule, pat in RISK + (RISK_IN_BUILD if in_build else []):
                if pat.search(line):
                    hits.append({"rule": rule, "path": path, "text": line[1:].strip()[:200]})
    per_rule: dict[str, int] = {}
    kept = []
    for h in hits:
        per_rule[h["rule"]] = per_rule.get(h["rule"], 0) + 1
        if per_rule[h["rule"]] <= 3:
            kept.append(h)
    return kept


# ---------------------------------------------------------------- security wording

_SECURITY = re.compile(
    r"\bvulnerabilit|\bexploit(able|ed|s)?\b|\bRCE\b|remote code execution|\bsecurity (fix|issue|hole|bug|flaw|bypass)"
    r"|\bauth(entication|orization) bypass|\bprivilege escalation", re.I)
# A published identifier or advisory: what the text talks about is public already.
# The name of a scanner or the words "security advisory" are not: they say nothing about what was found.
_DISCLOSED = re.compile(r"\bCVE-\d{4}-\d{4,}\b|\bGHSA(-[0-9a-z]{4}){3}\b|/security/advisories/GHSA|/advisories/GHSA|\bnvd\.nist\.gov/vuln/detail/"
                        r"|\bosv\.dev/vulnerability/", re.I)
# A library or image upgrade, by its title: "Upgrade Netty to 4.2.22", "Bump jackson from 2.21.1 to 2.21.2".
_UPGRADE = re.compile(r"\b(upgrad|bump|updat)\w*\b.{0,80}\b(to|from|version)\b\s+v?\d", re.I)


def publicly_disclosed(title, text) -> bool:
    """The item is about something that is public already: it names a published CVE or advisory, or upgrades a library."""
    return bool(_DISCLOSED.search(strip_comments(f"{title}\n{text}")) or _UPGRADE.search(title or ""))


def security_wording(title, text) -> bool:
    """The text reads like the report or the fix of a vulnerability that is not public yet: never comment on it.

    Vulnerabilities in libraries that are public already (a CVE, a GitHub security advisory, a scanner's
    finding) and the upgrades that fix them are ordinary work and are discussed in the open.
    """
    return bool(_SECURITY.search(strip_comments(f"{title}\n{text}"))) and not publicly_disclosed(title, text)


# ---------------------------------------------------------------- account


def account_signals(author: dict, t: dict) -> dict:
    """The account rules of the dev@pulsar thread on the open-PR limit.

    No public activity, or contributions to a very high number of public repositories in the last 12 months.
    Not applied to authors with a track record in the repository.
    """
    p = author.get("profile")
    out = {"trusted": False, "trusted_why": None, "no_public_activity": False, "high_repo_spread": False,
           "new_account": False, "reasons": []}
    # An account that contributes to a very high number of repositories needs a longer record here before it
    # counts as known: a handful of merged pull requests is what such an account collects everywhere.
    spread = max((p or {}).get("repos_with_prs") or 0, (p or {}).get("repos_with_commits") or 0)
    needed = t["trusted_merged_prs_spread"] if spread >= t["repo_spread"] else t["trusted_merged_prs"]
    if author.get("bypass_user"):
        out.update(trusted=True, trusted_why="listed in bypass_users in .asf.yaml")
    elif (author.get("merged_prs") or 0) >= needed:
        out.update(trusted=True, trusted_why=f"{author['merged_prs']} merged PRs in this repository")
    if not p:
        return out
    out["new_account"] = bool(p.get("created_at")) and days_since(p["created_at"]) < 730
    if out["trusted"]:
        return out
    contributions = p.get("public_contributions") or 0
    if contributions < t["min_public_contributions"]:
        out["no_public_activity"] = True
        out["reasons"].append(
            f"the GitHub profile shows almost no public activity in the last 12 months ({contributions} public contributions)")
    if spread >= t["repo_spread"]:
        out["high_repo_spread"] = True
        out["reasons"].append(f"the account contributed to {spread} public repositories in the last 12 months")
    return out


# ---------------------------------------------------------------- issue ownership


def issue_ownership(pr: dict, t: dict) -> list[dict]:
    """CONTRIBUTING.md, "AI coding agents", checks 2 and 3: who owns the issue, and is there other work on it.

    One entry per linked issue, with `kind`:
      own             the PR author reported the issue
      author-has-pr   the issue author has an open PR for it, opened before or after this one, whether or not they
                      ticked "willing to submit a PR" (they may have forgotten to)
      author-willing  the issue author ticked it, has no PR yet, and the issue is younger than the grace period
      earlier-pr      someone else opened a PR for the issue before this one
      free            nothing in the way (also when the issue is assigned to the PR author)

    `owner_engaged`: the issue's author, or a committer, said something that could be an agreement: a comment on
    the PR, or a comment on the issue that names the PR or its author. Only then can the judge's reading of the
    discussion ("this was agreed") lift an ownership objection.
    """
    me = pr["author"]["login"]
    out = []
    for i in pr.get("linked_issues", []):
        # Only other people's PRs: the author's own earlier PR is not competing work.
        others = [p for p in i.get("open_prs", []) if p["number"] != pr["number"] and p["author"] != me]
        refs = re.compile(rf"(?<![\w-]){re.escape(me)}(?![\w-])|#{pr['number']}\b|/pull/{pr['number']}\b", re.I)
        # An answer does not have to name anyone: whatever the reporter or a committer wrote on the issue after the
        # PR's author first wrote there may be the answer.
        asked_at = min((c["created_at"] for c in i.get("comments", []) if c["author"] == me), default=None)
        on_pr = pr.get("comments", []) + pr.get("reviews", []) + [c for th in pr.get("review_threads", []) for c in th["comments"]]
        # Words of a hand-over, not a mention of the issue: a review that says "this fixes #N" or talks about bundle
        # ownership is about the code, and its author may not have looked at who the issue belongs to.
        handoff = re.compile(r"\bgo ahead\b|\b(?:you can|feel free to|please) (?:take|work on|continue|pick)\b|\btake (?:this|it) over\b"
                             r"|\bhand(?:ed|ing)? (?:it|this|the issue) over\b|\bassign(?:ed|ing)? (?:it|this|the issue|you)\b"
                             r"|willing to submit", re.I)
        # The reporter said anything on the PR, or the reporter or a committer said something that could be about
        # who works on the issue. What was not read completely counts as said: nothing is enforced on a guess.
        engaged = bool(i.get("partial")) \
            or any(c["author"] == i["author"] and not c.get("is_bot") for c in on_pr) \
            or any(c.get("is_committer") and c["author"] != me and handoff.search(c.get("body") or "") for c in on_pr) \
            or any((c["author"] == i["author"] or c.get("is_committer")) and c["author"] != me
                   and (refs.search(c.get("body") or "") or (asked_at and c["created_at"] > asked_at))
                   for c in i.get("comments", []))
        base = {"issue": i["number"], "issue_author": i["author"], "willing": i["willing_to_submit_pr"], "owner_engaged": engaged,
                "issue_updated_at": i.get("updated_at")}
        by_issue_author = next((p for p in others if p["author"] == i["author"]), None)
        if i["author"] == me:
            out.append({**base, "kind": "own", "competing": [p["number"] for p in others]})
        elif i.get("state", "OPEN") != "OPEN":
            # A closed issue is nobody's to take.
            out.append({**base, "kind": "free", "closed": True})
        elif not i.get("closing", True):
            # Mentioned with a closing word in the text, but GitHub does not link it: not a claim on the issue.
            out.append({**base, "kind": "free", "mentioned": True})
        elif me in i.get("assignees", []):
            out.append({**base, "kind": "free", "assigned": True})
        elif by_issue_author:
            out.append({**base, "kind": "author-has-pr", "other_pr": by_issue_author["number"]})
        elif i["willing_to_submit_pr"] and days_since(i["created_at"]) < t["issue_author_grace_days"]:
            out.append({**base, "kind": "author-willing", "issue_age_days": int(days_since(i["created_at"]))})
        else:
            earlier = sorted((p for p in others if not p.get("is_draft") and p["created_at"] < pr["created_at"]),
                             key=lambda p: p["created_at"])
            if earlier:
                out.append({**base, "kind": "earlier-pr", "other_pr": earlier[0]["number"], "other_author": earlier[0]["author"]})
            else:
                out.append({**base, "kind": "free"})
    return out


# ---------------------------------------------------------------- review discussion


_NOT_BLOCKING = re.compile(r"non[- ]?blocking|not (?:a )?block|\bnit\b|\boptional\b|no action needed|\bresolved\b|\baddressed\b|\blgtm\b"
                           r"|looks good|feel free to ignore|follow[- ]?up|\b(?:is|are|now|been|both) fixed\b|\bthanks?(?: you)?[,.!]? (?:this|that|it)", re.I)


def _told(pr: dict, pattern: str) -> bool:
    """A committer already told the author about this, in their own words: the tool does not repeat it."""
    me = pr["author"]["login"]
    everything = pr.get("comments", []) + pr.get("reviews", []) + [c for th in pr.get("review_threads", []) for c in th["comments"]]
    return any(c.get("is_committer") and c["author"] != me and re.search(pattern, strip_comments(c.get("body")), re.I) for c in everything)


def review_state(pr: dict, wait_days: float = 3) -> dict:
    """Where the review stands, from each reviewer's latest verdict. The author's own reviews and bots do not count."""
    me = pr["author"]["login"]
    latest: dict[str, dict] = {}
    for r in pr.get("reviews", []):
        if r["author"] == me or r.get("is_bot"):
            continue
        if r.get("state") in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            latest[r["author"]] = r
    everything = pr.get("comments", []) + pr.get("reviews", []) + [c for th in pr.get("review_threads", []) for c in th["comments"]]
    others = [c for c in pr.get("comments", []) + pr.get("reviews", []) if c["author"] != me and not c.get("is_bot")]
    # The author's latest move: a push or something they wrote.
    moved = max([pr.get("last_commit_at") or ""] + [c["created_at"] or "" for c in everything if c["author"] == me])
    asking = {a: r["created_at"] or "" for a, r in latest.items() if r["state"] == "CHANGES_REQUESTED"}
    # The last word in the conversation is a reviewer's question, and the author has not moved since.
    spoken = sorted((c for c in pr.get("comments", []) + pr.get("reviews", []) if not c.get("is_bot") and (c.get("body") or "").strip()),
                    key=lambda c: c["created_at"] or "")
    last = spoken[-1] if spoken else None
    question = bool(last and last["author"] != me and "?" in strip_comments(last["body"]) and moved <= (last["created_at"] or "")
                    and not _NOT_BLOCKING.search(last["body"]) and days_since(last["created_at"]) >= wait_days)
    head = pr.get("head_sha")
    return {
        "question_by": [last["author"]] if question else [],
        # Approvals given on an earlier commit: the head has changed since the committer looked.
        "stale_approvals": sorted(a for a, r in latest.items() if r["state"] == "APPROVED" and r.get("is_committer")
                                  and head and r.get("commit") and r["commit"] != head),
        # Conversations that are open on the current code. Merging needs them resolved.
        "unresolved": sum(1 for th in pr.get("review_threads", []) if not th.get("is_resolved") and not th.get("is_outdated")),
        "title_told": _told(pr, r"\b(?:pr|pull request)[- ]title\b|\bsemantic title\b|\btitle (?:should|needs|must|does ?n['o’]t|is not|format|convention|scope)"),
        "local_build_told": _told(pr, r"build and run [^.\n]{0,40}locally|run the (?:affected )?tests locally|\./gradlew|setup-building"),
        "fork_ci_told": _told(pr, r"(?:fork|personal ci)[^.\n]{0,60}(?:did ?n[o'’]t|didn't|not|never|has ?n[o'’]t) (?:run|ran|start)"
                                  r"|ci (?:did ?n[o'’]t|didn't|did not) run in your fork"),
        "template_told": _told(pr, r"\b(pr|pull request) (template|description)\b|\btemplate\b"),
        # Changes requested, and the author has not pushed or written anything since: the author's turn.
        "changes_pending": sorted(a for a, at in asking.items() if moved <= at),
        # The author responded after the request: the reviewer's turn to look again.
        "changes_answered": sorted(a for a, at in asking.items() if moved > at),
        # A committer already pointed the author to Personal CI, in their own words.
        "personal_ci_asked": any(c.get("is_committer") and c["author"] != me and re.search(r"personal[- ]ci", c.get("body") or "", re.I)
                                 for c in everything),
        "committer_approvals": sorted(a for a, r in latest.items() if r["state"] == "APPROVED" and r.get("is_committer")),
        "other_approvals": sorted(a for a, r in latest.items() if r["state"] == "APPROVED" and not r.get("is_committer")),
        "changes_requested": sorted(a for a, r in latest.items() if r["state"] == "CHANGES_REQUESTED"),
        "approved_at": {a: r["created_at"] for a, r in latest.items() if r["state"] == "APPROVED"},
        "reviewed_by_committer": any(c.get("is_committer") for c in others),
        "reviewed": bool(others),
    }


def real_failures(pr: dict, flaky: tuple[str, ...] = (), gate: tuple[str, ...] = ()) -> list[str]:
    """The failed checks that say something about the change: not the flaky ones, and not the gate before the CI."""
    return [n for n in (pr.get("ci") or {}).get("failed", []) if not any(x.lower() in n.lower() for x in (*flaky, *gate))]


def ci_status(pr: dict, full_min: int, flaky: tuple[str, ...] = (), gate: tuple[str, ...] = ()) -> str:
    """green | partial | failing | not-run | flaky | cancelled | pending | none.

    `not-run`: the gate before the CI stopped it (the PR waits for reviews or the ready-to-test label, or it is
    stacked), and nothing else failed. It stays so after the PR became ready, until the CI is run again.

    `flaky`: the only failures are checks that are known to fail at random (and the roll-up checks that follow them).

    `partial`: the checks that ran passed, but only a few ran: the full CI waits for a maintainer's approval.
    `cancelled`: the rollup says failure but no check failed (a cancelled or superseded run).
    """
    ci = pr.get("ci")
    if ci is None:  # no per-check data
        return {"SUCCESS": "green", "FAILURE": "failing", "ERROR": "failing", "PENDING": "pending"}.get(pr.get("ci_state") or "", "none")
    if ci["failed"]:
        if real_failures(pr, flaky, gate):
            return "failing"
        return "not-run" if any(g.lower() in n.lower() for n in ci["failed"] for g in gate) else "flaky"
    if ci["pending"]:
        return "pending"
    if ci["state"] in ("FAILURE", "ERROR"):
        return "cancelled"
    if ci["state"] == "SUCCESS":
        return "green" if ci["total"] >= full_min else "partial"
    return "none"


def change_kind(paths: list[str]) -> str:
    """pip | docs | tests | code, from the changed paths."""
    if not paths:
        return "code"
    if all(p.startswith("pip/") for p in paths):
        return "pip"
    if all(p.endswith((".md", ".txt", ".png", ".svg")) or p.startswith("docs/") for p in paths):
        return "docs"
    if all("/src/test/" in p or p.startswith("tests/") for p in paths):
        return "tests"
    return "code"


_CHALLENGE = re.compile(r"\bare you (?:a |an )?(?:bot|ai\b|llm|agent)|generative tooling|AGENTS\.md|\bAI[- ](?:generated|slop|agent)"
                        r"|human[- ]in[- ]the[- ]loop|community (?:rules|guidelines)|\bunattended\b", re.I)


def challenge(pr: dict) -> dict:
    """A committer already asked the author about automated contributions or the community rules."""
    me = pr["author"]["login"]
    everything = pr.get("comments", []) + pr.get("reviews", []) + [c for th in pr.get("review_threads", []) for c in th["comments"]]
    asked = [c for c in everything if c.get("is_committer") and c["author"] != me and _CHALLENGE.search(strip_comments(c.get("body")))]
    if not asked:
        return {"count": 0, "by": [], "replied": False, "at": None}
    last = max(c["created_at"] or "" for c in asked)
    # Something the author wrote afterwards. Whether it answers the question takes reading: that is the judge's.
    replied = any(c["author"] == me and (c["created_at"] or "") > last and (c.get("body") or "").strip() for c in everything)
    return {"count": len(asked), "by": sorted({c["author"] for c in asked}), "replied": replied, "at": last}


def challenge_comments(pr: dict) -> list[dict]:
    """The committers' comments that challenge() found, for the judge's dossier."""
    me = pr["author"]["login"]
    everything = pr.get("comments", []) + pr.get("reviews", []) + [c for th in pr.get("review_threads", []) for c in th["comments"]]
    return [c for c in everything if c.get("is_committer") and c["author"] != me and _CHALLENGE.search(strip_comments(c.get("body")))]


_USAGE = re.compile(r"\bin (?:our |my )?prod(?:uction)?\b|\bproduction (?:clusters?|environment|deployment|workload|traffic|incident|outage|system)"
                    r"|\b(?:our|my) (?:\w+ )?(?:clusters?|deployment|brokers?|environment|setup|service|system|workload|customers?|company|team)\b"
                    r"|\bwe (?:run|operate|deploy|deployed|upgraded|observed|saw|hit|encountered|noticed|used|have been (?:running|using)|are (?:running|using))\b"
                    r"|\bI (?:configured|observed|saw|hit|encountered|noticed|deployed|upgraded|operate|run)\b|\bclusters? running\b", re.I)


def usage_hints(text) -> bool:
    """Wording that may describe the author's own deployment. Only decides whether the judge is asked about it."""
    return bool(_USAGE.search(strip_comments(text)))


def unanswered(pr: dict, t: dict) -> dict:
    """Open review threads where someone else spoke last and the author owes an answer.

    Not counted: resolved threads; a last comment that says it is not blocking or that the point is settled; a
    thread whose last commenter approved the PR afterwards; an outdated thread (the code under it has changed, and
    the push may be the answer).
    """
    me = pr["author"]["login"]
    last_push = pr.get("last_commit_at") or ""
    approved_at = review_state(pr)["approved_at"]
    found = []
    for th in pr.get("review_threads", []):
        if th.get("is_resolved") or not th.get("comments"):
            continue
        last = th["comments"][-1]
        body = last.get("body") or ""
        if last["author"] == me or last.get("is_bot") or _NOT_BLOCKING.search(body):
            continue
        if th.get("is_outdated"):
            continue
        if approved_at.get(last["author"], "") > (last["created_at"] or ""):
            continue
        if days_since(last["created_at"]) >= t["unanswered_days"]:
            found.append({"pushed_after": last_push > last["created_at"], "question": "?" in body,
                          "committer": bool(last.get("is_committer"))})
    return {"count": len(found), "ignored_while_pushing": sum(1 for x in found if x["pushed_after"]),
            "questions": sum(1 for x in found if x["question"]), "by_committer": sum(1 for x in found if x["committer"])}


# ---------------------------------------------------------------- local validation

_CANNOT = r"(?:could ?n[o'’]t|couldn[’']?t|can(?:no|['’])t|unable to|not able to|was ?n['’]t able to|did ?n['’]t|did not|have ?n['’]t|have not)"
_NOT_VALIDATED = re.compile(
    # In the first person: "the dispatcher did not run the filter" and "users cannot compile" describe a bug.
    rf"\b(?:I|we)(?: \w+){{0,2}} {_CANNOT} (?:\w+ ){{0,2}}(?:run|build|compile|execute|test)\b[^.\n]{{0,80}}\b(?:locally|on (?:this|my) machine|tests?|the build|gradle|maven)\b"
    r"|\bno (?:gradle|maven|jdk|java)(?: \w+)? (?:toolchain|installed|available|on (?:this|my) machine)"
    r"|\b(?:gradle|maven|jdk|java) (?:is|was) (?:not|n['’]t|un)\s?(?:available|installed)"
    r"|\blet (?:the )?CI be the judge\b|(?<!tests are )(?<!tests were )\b(?:not|never|un)\s?-?(?:compiled|built|tested|run) locally\b(?! by default)"
    r"|\b(?:based (?:only |solely )?on|(?:only|purely) (?:by|through|via)|verified (?:only )?(?:by|through|via)) (?:static analysis|code inspection|reading the code)\b", re.I)


def not_validated_locally(texts: list[str]) -> str | None:
    """The author says, in their own words, that the change was not built or its tests were not run locally.

    Returns the matching words (for the maintainer's summary; never posted), or None.
    """
    for t in texts:
        own = "\n".join(line for line in strip_comments(t).splitlines() if not line.lstrip().startswith(">"))
        m = _NOT_VALIDATED.search(own)
        if m:
            return re.sub(r"\s+", " ", m.group(0))[:120]
    return None


# ---------------------------------------------------------------- Personal CI


def fork_ci_claims(texts: list[str], author: str) -> list[dict]:
    """Links to a PR or a workflow run in the author's own fork: [{kind: 'pull'|'run', repo, id, url}]."""
    pat = re.compile(rf"https://github\.com/({re.escape(author)}/[\w.-]+)/(pull|actions/runs)/(\d+)", re.I | re.ASCII)
    seen: dict[str, dict] = {}
    for t in texts:
        for m in pat.finditer(str(t or "")):
            seen[m.group(0).lower()] = {"kind": "pull" if m.group(2) == "pull" else "run", "repo": m.group(1),
                                        "id": int(m.group(3)), "url": m.group(0)}
    return list(seen.values())
