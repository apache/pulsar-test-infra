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
"""What the last run saw, so that a run does not read or judge again what has not changed.

The state is a cache, never the truth. What was said and done is on GitHub (the labels, and the marker in the
tool's comment), and every rule that prevents a repeat reads it from there. A state that is missing, expired,
damaged or written by an older version of the rules is dropped, and the only cost is the work it would have saved.

The file is stored as a workflow artifact of a public repository, so anyone can read it: it holds what the public
run summary shows, and no more. The judge's own words and the reason of a withheld proposal are left out.

An entry is used again only while all of this holds:
  - the item's `updatedAt` is the one recorded (a comment, review, push, label or edit moves it),
  - none of the issues the decision rested on changed since the state was saved,
  - the run has the same settings (what is enforced, whether and with which model the judge is asked),
  - the entry is younger than its recheck time: rules that depend on the clock (waiting times, CI that finishes
    without touching the pull request) are looked at again after a few hours or a day,
  - the rules, the scripts and the configuration are the ones that made it.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

VERSION = 1
_LANES = (None, "pip", "needs-author", "ready-to-merge", "approved", "needs-review", "needs-first-review", "needs-maintainer")
_STATES = (None, "passed", "waiting", "maintainer")
_PRIORITIES = (None, "high", "medium", "low")


def _stamp(value) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", value))
SKILL_DIR = Path(__file__).resolve().parents[2]
_STAMP = "%Y-%m-%dT%H:%M:%SZ"
# What a stored row may carry: exactly what the summary table shows.
_ROW = ("kind", "number", "url", "author", "lane", "lane_why", "priority", "state", "flags", "value", "score", "skip")
PRUNE_DAYS = 30


def _now() -> datetime:
    return datetime.now(timezone.utc)


def fingerprint(cfg: dict) -> str:
    """Changes whenever the rules, the scripts or the configuration change: decisions made by another version are
    not reused."""
    h = hashlib.sha256()
    for path in sorted([*(SKILL_DIR / "scripts" / "triage_lib").glob("*.py"), SKILL_DIR / "scripts" / "triage.py",
                        SKILL_DIR / "references" / "rules.md"]):
        h.update(path.name.encode() + b"\0" + path.read_bytes())
    h.update(json.dumps({k: v for k, v in cfg.items() if k != "enforce"}, sort_keys=True, default=str).encode())
    return h.hexdigest()[:24]


def prompt_key(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()[:32]


class State:
    def __init__(self, path: str | None, cfg: dict, mode: str, reset: bool = False, settings: str = ""):
        self.settings = hashlib.sha256(settings.encode()).hexdigest()[:16]
        self.path = Path(path) if path else None
        self.mode, self.repo, self.fingerprint = mode, cfg["repo"], fingerprint(cfg)
        self.t = cfg["thresholds"]
        self.items: dict[str, dict] = {}
        # Lookups about people (see collect.export_people), each with the time it was made.
        self.people: dict[str, dict] = {}
        # The text of rule files of the default branch (see collect.repo_file): used only while its hash matches.
        self.files: dict = {}
        # What was found out about the repository (see collect.oversight_since), with the hash it is true for.
        self.facts: dict = {}
        self.saved_at: str | None = None
        self.note = "no state file given" if not self.path else None
        if self.path and reset:
            self.note = "the previous state was dropped on request"
        elif self.path:
            try:
                self._load()
            except Exception as e:  # whatever is wrong with the file, the run goes on without it
                self.items, self.people, self.saved_at = {}, {}, None
                self.note = f"the previous state could not be used and was dropped ({type(e).__name__})"

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text())
        except FileNotFoundError:
            self.note = "no previous state"
            return
        except (OSError, ValueError) as e:
            self.note = f"the previous state could not be read and was dropped ({type(e).__name__})"
            return
        want = {"version": VERSION, "repo": self.repo, "mode": self.mode, "fingerprint": self.fingerprint}
        now = _now().strftime(_STAMP)
        if not isinstance(data, dict) or not isinstance(data.get("items"), dict) or not _stamp(data.get("saved_at")) \
                or data["saved_at"] > now:
            self.note = "the previous state has an unknown form and was dropped"
            return
        for k, v in want.items():
            if data.get(k) != v:
                self.note = f"the previous state was made with another {k} and was dropped"
                return
        # The file is an artifact: every entry is checked, and one that does not fit is left out.
        latest = (_now() + timedelta(hours=self.t["state_recheck_hours"])).strftime(_STAMP)
        self.items = {k: e for k, e in data["items"].items() if self._valid(k, e) and e["recheck_at"] <= latest}
        self.saved_at = data["saved_at"]
        self.files = data.get("files") if isinstance(data.get("files"), dict) else {}
        self.facts = data.get("facts") if isinstance(data.get("facts"), dict) else {}
        people = data.get("people") if isinstance(data.get("people"), dict) else {}
        self.people = {k: e for k, e in people.items()
                       if isinstance(e, dict) and _stamp(e.get("at")) and e["at"] <= now and "value" in e
                       and e["at"] >= (_now() - timedelta(hours=self._people_hours(k, e["value"]))).strftime(_STAMP)}

    @staticmethod
    def _valid(key: str, e) -> bool:
        if not isinstance(e, dict) or not all(_stamp(e.get(k)) for k in ("updated_at", "checked_at", "recheck_at")):
            return False
        row = e.get("row")
        if not isinstance(row, dict) or row.get("kind") not in ("pr", "issue") or not isinstance(row.get("number"), int) \
                or row.get("lane") not in _LANES or row.get("state") not in _STATES or row.get("priority") not in _PRIORITIES \
                or not isinstance(row.get("skip"), (str, type(None))) or not isinstance(row.get("title"), str) \
                or not re.fullmatch(r"[A-Za-z0-9-]{1,39}(\[bot\])?", str(row.get("author"))) \
                or not all(isinstance(x, str) for x in row.get("lane_why") or []) \
                or not all(isinstance(row.get(k), list) for k in ("flags", "value", "requests", "proposals")) \
                or not all(isinstance(x, str) for k in ("flags", "value", "requests") for x in row[k]) \
                or not all(isinstance(p, dict) and isinstance(p.get("action"), str) and isinstance(p.get("reason"), str)
                           for p in row["proposals"]) \
                or not isinstance(row.get("lane_why") or [], list) or not isinstance(row.get("score") or 0, (int, float)):
            return False
        return (f"{row.get('kind')}/{row.get('number')}" == key and isinstance(e.get("settings"), str)
                and isinstance(e.get("depends"), list) and all(isinstance(n, int) for n in e["depends"])
                and isinstance(e.get("judge"), (dict, type(None))))

    # ------------------------------------------------------------ reading

    def unchanged(self, target: dict) -> dict | None:
        """The stored row of an item that needs no new look, or None."""
        e = self.items.get(f"{target['kind']}/{target['number']}")
        if not e or not target.get("updated_at") or e["updated_at"] != target["updated_at"]:
            return None
        if _now().strftime(_STAMP) >= e["recheck_at"] or e["settings"] != self.settings:
            return None
        # The link is built here, never taken from the file.
        return {**e["row"], "url": f"https://github.com/{self.repo}/{'pull' if target['kind'] == 'pr' else 'issues'}/{target['number']}"}

    def invalidate(self, changed_issues: set[int] | None) -> None:
        """Drop every row that rests on an issue that changed since the state was saved. `None`: which issues
        changed is not known, so every row that rests on any issue goes."""
        self.items = {k: e for k, e in self.items.items()
                      if not e["depends"] or (changed_issues is not None and not changed_issues & set(e["depends"]))}

    def verdict(self, target: dict, key: str) -> dict | None:
        """The verdict the judge gave when it was shown exactly this before."""
        j = (self.items.get(f"{target['kind']}/{target['number']}") or {}).get("judge")
        return j["verdict"] if j and j.get("key") == key and isinstance(j.get("verdict"), dict) else None

    # ------------------------------------------------------------ writing

    def record(self, item: dict, plan: dict, judge_key: str | None, verdict: dict | None, updated_at: str | None = None) -> None:
        now = _now()
        young = (now - datetime.strptime(item["created_at"], _STAMP).replace(tzinfo=timezone.utc)) < timedelta(days=1)
        pending = item["kind"] == "pr" and (item.get("ci_state") in ("PENDING", "EXPECTED") or (item.get("ci") or {}).get("pending"))
        hours = self.t["state_recheck_soon_hours"] if young or pending else self.t["state_recheck_hours"]
        private = any(p.get("private") for p in plan.get("proposals") or [])
        row = {k: plan.get(k) for k in _ROW}
        row["title"] = (plan.get("title") or "")[:120]
        row["requests"] = sorted({r["code"] for r in plan.get("requests") or []})
        # A withheld reason stays withheld: the stored row says only that a maintainer is needed.
        row["proposals"] = [{"action": p["action"], "reason": "needs a maintainer's look" if p.get("private") else p["reason"]}
                            for p in plan.get("proposals") or [] if not p.get("enforced")]
        # The verdict is kept only when it says nothing against the item or its author: the file is public, and a
        # judgement that the plan did not make public does not belong in it. Such an item is judged again.
        judge = None
        adverse = verdict and (verdict.get("low_effort") in ("some", "strong") or verdict.get("security_sensitive")
                               or verdict.get("is_support_question") or verdict.get("needs_info") or verdict.get("quality") == "low")
        if judge_key and verdict and not private and not adverse:
            # No text of the model's own: a quote is kept only with the claim it was verified for.
            keep = {"real_user_quote": verdict.get("real_user") == "strong", "oversight_quote": bool(verdict.get("confirmed_oversight"))}
            judge = {"key": judge_key, "verdict": {k: ("" if k.endswith("_quote") and not keep.get(k) else v)
                                                   for k, v in verdict.items() if k != "note"}}
        self.items[f"{item['kind']}/{item['number']}"] = {
            "updated_at": updated_at or item["updated_at"], "checked_at": now.strftime(_STAMP),
            "recheck_at": (now + timedelta(hours=hours)).strftime(_STAMP),
            "depends": sorted({i["number"] for i in item.get("linked_issues") or []}), "row": row, "judge": judge,
            "settings": self.settings}

    def _people_hours(self, key: str, value) -> float:
        """How long a lookup is reused. An account that contributed to very many repositories in the last 12 months
        stays over that line for a long time, so that finding is kept for weeks; everything else for a day,
        the profile without public activity included, because that can change at any time."""
        if key.startswith("profile|") and isinstance(value, dict):
            figures = [value.get(k) for k in ("repos_with_prs", "repos_with_commits")]
            if all(isinstance(x, int) for x in figures) and max(figures) >= self.t["repo_spread"]:
                return self.t["state_profile_spread_days"] * 24
        return self.t["state_people_hours"]

    def known_people(self) -> dict:
        return {k: e["value"] for k, e in self.people.items()}

    def remember_people(self, looked_up: dict) -> None:
        """Keep the time of the first lookup: an entry is read again after `state_people_hours`, not kept alive."""
        now = _now().strftime(_STAMP)
        self.people = {k: (self.people[k] if k in self.people and self.people[k]["value"] == v else {"value": v, "at": now})
                       for k, v in looked_up.items()}

    def forget(self, kind: str, number: int) -> None:
        self.items.pop(f"{kind}/{number}", None)

    def save(self) -> None:
        if not self.path:
            return
        now = _now()
        keep_after = (now - timedelta(days=PRUNE_DAYS)).strftime(_STAMP)
        items = {k: e for k, e in self.items.items() if e["checked_at"] >= keep_after}
        data = {"version": VERSION, "repo": self.repo, "mode": self.mode, "fingerprint": self.fingerprint,
                "saved_at": self.saved_at_next, "items": items, "people": self.people, "files": self.files,
                "facts": self.facts}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1, sort_keys=True))
        os.replace(tmp, self.path)

    # The time this run started reading: what changes during the run is seen as changed by the next one.
    saved_at_next: str = ""

    def start(self) -> None:
        self.saved_at_next = _now().strftime(_STAMP)
