#!/usr/bin/env -S uv run
# /// script
# requires-python = ">=3.11"
# dependencies = ["claude-agent-sdk==0.2.189"]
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
"""Triage of Apache Pulsar pull requests and issues.

  triage.py list     [--prs|--issues] [--limit N]           what would be triaged now
  triage.py collect  --pr N | --issue N [--patches]         facts and hard signals for one item, as JSON
  triage.py decide   --pr N | --issue N [--verdict FILE]    the plan for one item, given a verdict (JSON; - is stdin)
  triage.py run      [--pr N]... [--issue N]... [--prs] [--issues] [--limit N] [--no-llm]
  triage.py labels                                          the triage labels the repository lacks

Everything is a dry run unless --apply is given. Nothing from a PR is ever checked out, built or run.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from triage_lib import actions, collect, decide  # noqa: E402
from triage_lib.config import load_config  # noqa: E402


def _targets(args, cfg) -> list[dict]:
    out = [{"kind": "pr", "number": n, "reason": "requested"} for n in args.pr or []]
    out += [{"kind": "issue", "number": n, "reason": "requested"} for n in args.issue or []]
    if out:
        return out
    kinds = [k for k, on in (("pr", args.prs), ("issue", args.issues)) if on] or ["pr", "issue"]
    for kind in kinds:
        out += collect.candidates(cfg["repo"], kind, cfg, args.order)
    return out


def _one(args) -> tuple[str, int]:
    if bool(args.pr) == bool(args.issue):
        sys.exit("give exactly one of --pr N or --issue N")
    return ("pr", args.pr[0]) if args.pr else ("issue", args.issue[0])


PROVISIONAL = ("provisional: the author's permission on the repository could not be read with this token (GitHub "
               "shows it only to a token with push access). The author is taken for a contributor, and nobody else "
               "whose permission could not be read counts as a committer either, reviewers and commenters among them. "
               "A run with --apply skips this item.")


def _collect(args, cfg, kind: str, number: int, author: str | None = None) -> dict:
    """The item, read for this run. Nothing is decided on partial data, but a run that writes nothing makes a plan
    when the only gap is the author's permission: a contributor's token cannot read it, and the plan is then marked
    as provisional. With --apply the item is skipped (decide.skip_reason)."""
    item = collect.collect(cfg["repo"], kind, number, cfg, author)
    if args.apply or item["incomplete"] != [collect.PERMISSION_UNREAD]:
        return item
    return {**item, "incomplete": [], "author": {**item["author"], "is_committer": False}, "provisional": PROVISIONAL}


def _lite(item: dict, patches: bool) -> dict:
    out = dict(item)
    if not patches and "files" in out:
        out["files"] = [{k: v for k, v in f.items() if k != "patch"} for f in out["files"]]
    return out


def _is_committer(repo: str, t: dict) -> bool:
    """Looked up only for those who may have write access (see WRITE_ASSOCIATIONS)."""
    return t.get("association") in collect.WRITE_ASSOCIATIONS and bool(collect.is_committer(repo, t["author"]))


# In a GitHub Actions run the log and the job summary are public.
PUBLIC_OUTPUT = bool(os.environ.get("GITHUB_ACTIONS"))


def _reason(p: dict) -> str:
    return "needs a maintainer's look" if p.get("private") and PUBLIC_OUTPUT else p["reason"]


def cmd_list(args, cfg):
    shown = {"pr": 0, "issue": 0}
    for t in _targets(args, cfg):
        committer = _is_committer(cfg["repo"], t)
        if committer and t["kind"] == "issue" and t["reason"] == "new":
            continue
        if shown[t["kind"]] >= args.limit:
            continue
        shown[t["kind"]] += 1
        if committer and t["kind"] == "pr":
            t["reason"] = "rank"
        print(f"{t['kind']:5} #{t['number']:<6} {t['reason']:10} {t.get('association') or '':22} {t.get('author') or '':20} {t.get('title', '')[:70]}")


def cmd_collect(args, cfg):
    kind, number = _one(args)
    item = _collect(args, cfg, kind, number)
    sig = decide.compute_signals(item, cfg)
    json.dump({"item": _lite(item, args.patches), "signals": sig, "skip": decide.skip_reason(item),
               "questions": decide.questions(item, sig),
               "verdict_fields": {k: list(v) for k, v in decide.VERDICT_FIELDS[kind].items()},
               "quote_fields": list(decide.QUOTE_FIELDS[kind])}, sys.stdout, indent=1)
    print()


def _print_plan(plan: dict, done: list[str] | None, verbose: bool):
    # A title is the contributor's text and the log is read by the runner: no workflow commands in it.
    title = plan["title"][:80].replace("::", ": :").replace("##[", "## [")
    head = f"{plan['kind']} #{plan['number']} @{plan['author']}: {title}"
    if plan["skip"]:
        print(f"{head}\n  skipped: {plan['skip']}")
        return
    print(head)
    print(f"  state: {plan['state'] or 'ranked only (committer)'}   priority: {plan['priority']}   flags: {', '.join(plan['flags']) or '-'}"
          f"   value: {', '.join(plan['value']) or '-'}   judge: {', '.join(plan['asked']) or ('yes' if plan['llm'] else 'not asked')}")
    if plan["lane"]:
        print(f"  lane: {plan['lane']} ({'; '.join(plan['lane_why'])})")
    if plan["why"]:
        print(f"  score {plan['score']}: {', '.join(plan['why'])}")
    for r in plan["requests"]:
        print(f"  request: {r['code']}")
    for p in plan["proposals"]:
        print(f"  {'ENFORCED' if p['enforced'] else 'proposal'}: {p['action']}: {_reason(p)}")
    for n in plan["notes"]:
        print(f"  note: {n}")
    if plan["llm"] and plan["verdict"].get("note") and not PUBLIC_OUTPUT:  # the model's words stay out of public logs
        print(f"  judge: {plan['verdict']['note']}")
    for a in (done if done is not None else actions.describe(plan)):
        print(f"  {'did' if done is not None else 'would'}: {a}")
    if verbose and (plan["comment"] or plan["review"]):
        print("  ---- text ----")
        print("  " + (plan["comment"] or plan["review"]["body"]).replace("\n", "\n  "))


def cmd_decide(args, cfg):
    kind, number = _one(args)
    verdict = None
    if args.verdict:
        verdict = json.loads(sys.stdin.read() if args.verdict == "-" else Path(args.verdict).read_text())
        _, errors = decide.validate_verdict(kind, verdict)
        if errors:
            sys.exit("invalid verdict: " + "; ".join(errors))
    item = _collect(args, cfg, kind, number)
    plan = decide.decide(item, cfg, verdict)
    done = actions.apply(cfg["repo"], plan, cfg) if args.apply else None
    if not args.apply and not plan["skip"]:
        why = actions.stale(cfg["repo"], plan)
        if why:
            print(f"note: an apply would be skipped: {why}")
    _print_plan(plan, done, True)


def _summary(results: list[dict], applied: bool, unchanged: list[dict] | None = None, state_note: str | None = None,
             older: dict | None = None) -> str:
    # Items that did not change since the last run keep their row, so that the table is the whole queue.
    kept = [{"plan": {**row, "requests": [{"code": c} for c in row.get("requests") or []], "proposals": [], "verdict": {},
                      "kept_proposals": row.get("proposals") or []},
             "done": ["unchanged since the last run"], "unchanged": True} for row in unchanged or []]
    fresh = len([r for r in results if not r["plan"]["skip"]])
    results = results + kept
    rows = [r for r in results if not r["plan"]["skip"]]
    lines = [f"## Pulsar triage ({'applied' if applied else 'dry run'})", "",
             f"{fresh} triaged, {len(results) - len(rows)} skipped"
             + (f", {len(kept)} unchanged since the last run and not read again" if kept else "") + "."
             + (f" State: {state_note}." if state_note else ""), ""]
    if rows:
        lines += ["| Item | Author | Lane | Priority | State | Flags | Requests | Actions |", "|---|---|---|---|---|---|---|---|"]
        # The order a maintainer would go through them: what can be merged, then what waits for a review, by rank.
        # First reviews and re-reviews are one queue: the rank decides between them.
        lanes = {"needs-maintainer": -1, "ready-to-merge": 0, "approved": 1, "needs-first-review": 2, "needs-review": 2, "pip": 3, "needs-author": 4, None: 5}
        for r in sorted(rows, key=lambda r: (lanes[r["plan"]["lane"]], -(r["plan"].get("score") or 0))):
            p = r["plan"]
            acts = r["done"] if applied or r.get("unchanged") else actions.describe(p)
            lane = f"{p['lane']}: {'; '.join(p['lane_why'])}" if p["lane"] else "-"
            lines.append(f"| [{p['kind']} #{p['number']}]({p['url']}) | `{p['author']}` | {lane} | {p['priority'] or '-'} | "
                         f"{p['state'] or 'ranked only'} | {', '.join(p['flags'] + p['value']) or '-'} | "
                         f"{', '.join(x['code'] for x in p['requests']) or '-'} | {'; '.join(acts) or '-'} |")
    proposals = [(r["plan"], p) for r in rows for p in r["plan"]["proposals"] if not p["enforced"]]
    proposals += [(r["plan"], p) for r in rows for p in r["plan"].get("kept_proposals", [])]
    if proposals:
        lines += ["", "### Waiting for a maintainer", ""]
        lines += [f"- [{pl['kind']} #{pl['number']}]({pl['url']}): **{p['action']}**: {_reason(p)}" for pl, p in proposals]
    failed = [r for r in rows if r.get("llm_error")]
    if failed:
        lines += ["", "### Judged from hard signals only", ""]
        lines += [f"- #{r['plan']['number']}: {r['llm_error']}" for r in failed]
    provisional = [r for r in rows if r["plan"].get("provisional")]
    if provisional:
        lines += ["", "### Provisional plans", ""]
        lines += [f"- #{r['plan']['number']}: {r['plan']['provisional']}" for r in provisional]
    broken = [r for r in results if r.get("failed")]
    if broken:
        lines += ["", "### Failed", ""]
        lines += [f"- #{r['plan']['number']}: {r['failed']}" for r in broken]
    if older and older["since"] is None:
        lines += ["", "### Issues", "", "Since when the triage is in use could not be found out: no new issues were picked up in this run."]
    elif older:
        n = "An unknown number of" if older["count"] is None else older["count"]
        lines += ["", "### Older issues", "",
                  f"Issues opened before {older['since']}, when the triage was taken into use, are not picked up. {n} open "
                  f"issue(s) from before that have no triage label: [list]({older['url']}). A committer can add the "
                  "`triage/retriage` label to an issue to have it triaged."]
    unread = [r for r in results if (r["plan"]["skip"] or "").startswith("could not be read")]
    if unread:
        lines += ["", "### Not triaged: incomplete data", ""]
        lines += [f"- #{r['plan']['number']}: {r['plan']['skip']}" for r in unread]
    return "\n".join(lines) + "\n"


def cmd_run(args, cfg):
    repo = cfg["repo"]
    use_llm = not args.no_llm
    results, failures, judge_failures = [], 0, 0
    # The limit is per kind, and ranking committers' PRs has its own, so that neither crowds out the other.
    triaged, ranked = {"pr": 0, "issue": 0}, 0
    from triage_lib.state import State, prompt_key
    # A row is reused only by a run with the same settings: what is enforced, and whether and with which model the
    # judge is asked.
    settings = json.dumps([cfg["enforce"], use_llm, args.model, bool(os.environ.get("LLMAO_KEY"))], sort_keys=True)
    state = State(args.state, cfg, "apply" if args.apply else "dry-run", reset=args.reset_state, settings=settings)
    state.start()
    collect.import_people(repo, state.known_people(), trust_at=cfg["thresholds"]["trusted_merged_prs"])
    collect.import_files(state.files)
    collect.import_facts(state.facts)
    if state.saved_at:
        # Before anything else: rows that rest on an issue that changed are dropped now, because this run may not
        # reach their items, and the next run only sees what changes after this one started.
        state.invalidate(collect.issues_changed_since(repo, state.saved_at))
    unchanged = []
    queue = _targets(args, cfg)
    seen: set = set()
    for t in queue:
        if (t["kind"], t["number"]) in seen:
            continue
        requested = t["reason"] in ("requested", "displaced")
        row = None if requested else state.unchanged(t)
        if row:
            # Nothing happened on it since the last run looked: not read, not judged, and not counted in the limit.
            unchanged.append(row)
            continue
        if not requested and triaged[t["kind"]] >= args.limit:
            continue
        committer = _is_committer(repo, t)
        # A committer's issue is not triaged, and a committer's pull request is only ranked.
        if committer and not requested and (t["kind"] == "issue" and t["reason"] == "new" or t["kind"] == "pr" and ranked >= args.limit):
            continue
        seen.add((t["kind"], t["number"]))
        try:
            item = _collect(args, cfg, t["kind"], t["number"], t.get("author"))
        except Exception as e:  # one unreadable item does not stop the run
            print(f"{t['kind']} #{t['number']}: could not be read: {e}", file=sys.stderr)
            failures += 1
            continue
        sig = decide.compute_signals(item, cfg)
        verdict, llm_error, judge_stats, judge_key = None, None, None, None
        wanted = use_llm and not decide.skip_reason(item) and not decide.rank_only(item) \
            and (t["kind"] == "issue" or bool(decide.questions(item, sig)))
        if wanted:
            from triage_lib import agent
            parts = agent.prompt_parts(item, sig, cfg, args.model)
            judge_key = prompt_key(*parts) if parts else None
            verdict = state.verdict(t, judge_key) if judge_key else None
        if verdict is not None:
            # The judge was shown exactly this before: its answer is used again.
            judge_stats = {"asked": decide.questions(item, sig) or ["issue"], "turns": 0, "calls": [], "seconds": 0, "cost_usd": 0,
                           "usage": {"input_tokens": 0, "output_tokens": 0}, "cached": True}
        elif wanted and judge_failures >= 3:
            # The gateway is down: no more waiting for it in this run.
            llm_error = "the judge was not called: it failed three times in a row in this run"
        elif wanted:
            from triage_lib import agent
            res = asyncio.run(agent.judge(item, sig, cfg, model=args.model, permission_mode=args.permission_mode,
                                          log=(lambda m: print(f"    {m}", file=sys.stderr, flush=True)) if args.verbose else None))
            verdict, llm_error = res["verdict"], res["error"]
            judge_failures = judge_failures + 1 if llm_error and verdict is None else 0
            judge_stats = {k: res[k] for k in ("asked", "turns", "calls", "usage", "seconds", "cost_usd")} if res["asked"] else None
            if args.verbose or llm_error:
                print(f"  judge #{item['number']}: asked={res['asked']} turns={res['turns']} usage={res['usage']} error={llm_error}", file=sys.stderr)
        plan = decide.decide(item, cfg, verdict, sig)
        # The reporter of an issue has this PR for it: the other open PRs for that issue are looked at again in
        # this run, whatever label they carry, because the reporter's PR takes precedence over them.
        for o in sig.get("ownership", []) if t["kind"] == "pr" else []:
            for n in o.get("competing", []) if o["kind"] == "own" else []:
                if ("pr", n) not in seen:
                    # Also when it was a candidate that was skipped as unchanged or is over the limit.
                    unchanged[:] = [r for r in unchanged if (r.get("kind"), r.get("number")) != ("pr", n)]
                    queue.append({"kind": "pr", "number": n, "reason": "displaced"})
        # Figures about the author that came from the state are good enough to find nothing. Before a comment,
        # a review or a close rests on them, they are read again from GitHub and the plan is made again.
        if item["author"].get("from_state") and (plan.get("comment") or plan.get("review") or plan.get("close") or plan["flags"]):
            collect.refresh_person(repo, item["author"]["login"])
            try:
                item = _collect(args, cfg, t["kind"], t["number"])
            except Exception as e:
                print(f"{t['kind']} #{t['number']}: could not be read again: {e}", file=sys.stderr)
                failures += 1
                continue
            sig = decide.compute_signals(item, cfg)
            plan = decide.decide(item, cfg, verdict, sig)
        # A reply that could be the author's confirmation was not read (no judge, or it did not answer): the waiting
        # label keeps its date, so that the reply still counts as new for the next run.
        if verdict is None and "oversight" in decide.questions(item, sig):
            plan["refresh_waiting"] = False
        done, failed = None, None
        if args.apply and not plan["skip"] and llm_error and verdict is None and plan["state"] == "passed":
            # A question was asked and not answered: "passed" would be final, so the item is left for the next run.
            done = ["skipped: the judge did not answer, so nothing is decided yet"]
        elif args.apply and not plan["skip"]:
            try:
                done = actions.apply(repo, plan, cfg)
            except Exception as e:
                failed = f"apply failed part-way: {e}"
                done = [f"FAILED: {e}"]
                failures += 1
        _print_plan(plan, done, args.verbose)
        results.append({"plan": plan, "done": done or [], "llm_error": llm_error, "failed": failed, "judge": judge_stats})
        # Remembered only when the decision is complete: an item whose judge did not answer, or whose plan was
        # not carried out, is looked at again by the next run.
        settled = not failed and not (llm_error and verdict is None) and not any(d.startswith("skipped:") for d in done or []) \
            and not (plan["skip"] or "").startswith("could not be read") and not plan["provisional"]
        if settled:
            # Recorded with the date of what was read. After this run wrote to the item its date is newer, so the
            # next run reads it once more if it is still selected: an answer that arrived in between is not lost.
            state.record(item, plan, judge_key, plan["verdict"] if verdict is not None else None)
        else:
            state.forget(t["kind"], t["number"])
        state.remember_people(collect.export_people(repo))
        state.save()
        if plan["rank_only"]:
            ranked += 1
        elif not plan["skip"]:
            triaged[t["kind"]] += 1
    state.remember_people(collect.export_people(repo))
    state.files = collect.export_files(repo) or state.files
    state.facts = collect.export_facts() or state.facts
    state.save()
    unchanged = [r for r in unchanged if (r.get("kind"), r.get("number")) not in seen]  # read after all, as displaced
    # Said only by a run that went through the queue of issues, not by one that was given numbers.
    older = collect.older_issues(repo, cfg) if not (args.pr or args.issue) and (args.issues or not args.prs) else None
    summary = _summary(results, args.apply, unchanged, state.note, older)
    for path in filter(None, [args.summary, os.environ.get("GITHUB_STEP_SUMMARY")]):
        with open(path, "a") as f:
            f.write(summary)
    if args.json:
        Path(args.json).write_text(json.dumps(results, indent=1))
    print(f"\n{triaged['pr']} PRs and {triaged['issue']} issues triaged, {ranked} committer PRs ranked "
          f"({'applied' if args.apply else 'dry run'})." + (f" {failures} failed." if failures else "")
          + (f" {len(unchanged)} unchanged since the last run, not read again." if unchanged else "")
          + (f" State: {state.note}." if state.note and args.state else ""))
    if failures:
        sys.exit(1)


def cmd_labels(args, cfg):
    missing = actions.ensure_labels(cfg["repo"], cfg, args.apply)
    print(("created: " if args.apply else "missing (dry run): ") + (", ".join(missing) or "none"))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["list", "collect", "decide", "run", "labels"])
    ap.add_argument("--repo")
    ap.add_argument("--pr", type=int, action="append")
    ap.add_argument("--issue", type=int, action="append")
    ap.add_argument("--prs", action="store_true", help="only pull requests")
    ap.add_argument("--issues", action="store_true", help="only issues")
    ap.add_argument("--limit", type=int, default=10, help="at most this many items per kind (default 10)")
    ap.add_argument("--order", default="updated-desc", help="search order for untriaged items (default updated-desc)")
    ap.add_argument("--apply", action="store_true", help="write to GitHub; without it everything is a dry run")
    ap.add_argument("--no-llm", action="store_true", help="hard signals only, no agent")
    ap.add_argument("--model")
    ap.add_argument("--permission-mode", choices=["dontAsk", "default", "bypassPermissions"])
    ap.add_argument("--verdict", help="decide: a verdict as JSON (file, or - for stdin)")
    ap.add_argument("--patches", action="store_true", help="collect: include the patches")
    ap.add_argument("--enforce-close", action="store_true", help="let the run close PRs instead of proposing it")
    ap.add_argument("--enforce-request-changes", action="store_true", help="let the run submit blocking reviews")
    ap.add_argument("--state", help="a JSON file with what the last run saw: unchanged items are not read or judged again")
    ap.add_argument("--reset-state", action="store_true", help="drop the previous state and start a new one")
    ap.add_argument("--summary", help="append the run summary (markdown) to this file")
    ap.add_argument("--json", help="write the plans to this file")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    overrides: dict = {"enforce": {}}
    if args.repo:
        overrides["repo"] = args.repo
    if args.enforce_close:
        overrides["enforce"]["close"] = True
    if args.enforce_request_changes:
        overrides["enforce"]["request_changes"] = True
    cfg = load_config(overrides)
    {"list": cmd_list, "collect": cmd_collect, "decide": cmd_decide, "run": cmd_run, "labels": cmd_labels}[args.command](args, cfg)


if __name__ == "__main__":
    main()
