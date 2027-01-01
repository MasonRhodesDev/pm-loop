from __future__ import annotations
import re
from . import events, queue
from .paths import MAX_PATHS, first_overlap

LANE_BRANCH_RE = re.compile(r"dev/(\d+)-")

def snapshots(cfg: dict, repos: list[str] | None = None, live: bool = False) -> dict[str, dict]:
    saved = {} if live else queue.load_state(cfg)
    return {repo: saved[repo] if "open_issues" in saved.get(repo, {}) else events.snapshot(repo, cfg) for repo in repos or cfg["repos"]}

def _issues_with_pr(prs: dict) -> set[int]:
    linked = {n for pr in prs.values() for n in events.linked_issues(pr["body"])}
    linked |= {n for pr in prs.values() for n in pr.get("closes", [])}
    return linked | {int(m.group(1)) for pr in prs.values() if (m := LANE_BRANCH_RE.match(pr["branch"]))}

def _candidates(cfg: dict, snaps: dict[str, dict]) -> list[dict]:
    rows = []
    for repo, snap in snaps.items():
        has_pr = _issues_with_pr(snap["prs"])
        for n, i in snap.get("open_issues", {}).items():
            if cfg["labels"]["needs_owner"] not in i["labels"] and int(n) not in has_pr:
                rows.append({"repo": repo, "issue": int(n), "title": i["title"], "first": cfg["backlog"]["first_label"] in i["labels"],
                             "created": i["created"], "paths": i["paths"]})
    return sorted(rows, key=lambda r: (not r["first"], r["created"], r["repo"], r["issue"]))

def _open_work(repo: str, snap: dict, active: list[dict]) -> list[tuple[str, list[str]]]:
    issue_paths = {n: i["paths"] for n, i in snap.get("open_issues", {}).items()}
    prs = [(f"changed by open PR #{n}", pr.get("files", [])) for n, pr in snap["prs"].items()]
    return prs + [(f"named by issue #{lane['number']}, which has a running lane", issue_paths.get(str(lane["number"]), []) if lane["kind"] == "dev" else [])
                  for lane in active if lane["repo"] == repo]

def _hold(row: dict, lanes: list[dict], work: list[tuple[str, list[str]]]) -> str | None:
    own = {lane["status"] for lane in lanes if (lane["kind"], lane["repo"], lane["number"]) == ("dev", row["repo"], row["issue"])}
    if "running" in own:
        return "a dev lane for this issue is running"
    if own:
        return f"its dev lane ended and no PR is open, so start it by hand with `pm lane dev {row['repo']} {row['issue']}`"
    return next((f"{hit[0]} overlaps {hit[1]}, {where}" for where, others in work if (hit := first_overlap(row["paths"], others))), None)

def _start_reason(row: dict, work: list[tuple[str, list[str]]]) -> str:
    if not work:
        return "no other work is open in this repo"
    if len(row["paths"]) >= MAX_PATHS:
        return f"names {MAX_PATHS} files or more, so overlap is unknown"
    return "no named file overlaps open work" if row["paths"] else "names no file, so overlap is unknown"

def plan(cfg: dict, snaps: dict[str, dict], lanes: list[dict], limit: int | None = None) -> dict:
    cap = cfg["backlog"]["max_lanes"]
    active = [lane for lane in lanes if lane["status"] == "running"]
    running = [lane["id"] for lane in active if lane["role"] == "dev"]
    slots = max(0, cap - len(running))
    if limit is not None:
        slots = max(0, min(slots, limit))
    work = {repo: _open_work(repo, snap, active) for repo, snap in snaps.items()}
    rows = _candidates(cfg, snaps)
    for row in rows:
        taken = work[row["repo"]]
        if held := _hold(row, lanes, taken):
            row.update(decision="held", reason=held)
        elif not slots:
            row.update(decision="wait", reason=f"no free lane under the cap of {cap} (backlog.max_lanes)")
        else:
            row.update(decision="start", reason=_start_reason(row, taken))
            taken.append((f"named by issue #{row['issue']}, which starts first", row["paths"]))
            slots -= 1
    return {"auto_start": cfg["backlog"]["auto_start"], "max_lanes": cap, "running": running, "issues": rows}
