from __future__ import annotations
import json
from . import gh, queue, classify, clock, events, backlog, lane

BACKLOG_ROWS = 20
REASON_LENGTH = 240

def build(cfg: dict, repos: list[str] | None = None, use_state: bool = True) -> dict:
    snaps = backlog.snapshots(cfg, repos, live=not use_state)
    rows, asks = [], []
    for repo, snap in snaps.items():
        for n, pr in snap["prs"].items():
            v = pr.get("verdict") or {}
            at_tip = bool(v) and pr["sha"].startswith(v.get("tip", "x"))
            if pr["draft"]:
                nxt = "draft: wait"
            elif cfg["labels"]["needs_owner"] in pr["labels"]:
                nxt = "held: needs-owner"
            elif (hold := events.linked_needs_owner(repo, pr.get("body") or "", cfg))["flagged"] or hold["errs"]:
                held_num = (hold["flagged"] or hold["errs"])[0].split()[0].rstrip(":")
                nxt = f"held: needs-owner (linked {held_num})" if hold["flagged"] else f"held: linked {held_num} could not be verified"
            elif not v:
                nxt = "needs review (pm classify → brief reviewer)"
            elif v["verdict"] == "BLOCKED" and at_tip:
                nxt = "blocked: brief dev lane with the verdict"
            elif not at_tip:
                nxt = "verdict stale: pm review-needed"
            elif pr["checks"] == "pending":
                nxt = "CLEAR at tip, CI pending: nothing to do"
            elif pr["checks"] == "failure":
                nxt = "CLEAR at tip, CI red: brief dev lane"
            else:
                nxt = "MERGE CANDIDATE: pm merge"
            rows.append({"repo": repo, "pr": int(n), "title": pr["title"][:60], "sha": pr["sha"][:7], "checks": pr["checks"],
                         "verdict": (v.get("verdict", "-") + ("" if at_tip or not v else "(stale)")), "labels": pr["labels"], "next": nxt})
        for n, i in snap["issues"].items():
            asks.append({"repo": repo, "issue": int(n), "title": i["title"][:70], "comments": i["comments"]})
    return {"prs": rows, "owner_asks": asks, "queue": queue.pending(cfg), "backlog": backlog.plan(cfg, snaps, lane.status(cfg)),
            "lanes": [_lane(c, clock.limit(cfg, c.role)) for c in clock.running(cfg)], "limit_faults": clock.faults(cfg)}

def _lane(c: clock.Clock, limit: clock.Limit) -> dict:
    spent = c.elapsed()
    return {"lane": c.name, "role": c.role, "active_minutes": round(spent.active, 1), "wall_minutes": round(spent.wall, 1), "limit_minutes": limit.minutes,
            "over_limit": clock.over(spent, limit), "last_call_minutes_ago": round(c.silent_minutes(), 1)}

def _cell(text: str, limit: int) -> str:
    return " ".join(text.split())[:limit].replace("|", "\\|")

def _render_backlog(b: dict) -> list[str]:
    out = ["", "## Backlog", f"Running lanes: {', '.join(b['running']) or 'none'} ({len(b['running'])} of {b['max_lanes']}). auto_start is {'on' if b['auto_start'] else 'off'}.", ""]
    if not b["issues"]:
        return out + ["- none"]
    out += ["| repo | issue | title | first label | opened | next |", "|---|---|---|---|---|---|"]
    for r in b["issues"][:BACKLOG_ROWS]:
        out.append(f"| {r['repo'].split('/')[-1]} | #{r['issue']} | {_cell(r['title'], 60)} | {'yes' if r['first'] else 'no'} | {r['created'][:10]} | {r['decision']}: {_cell(r['reason'], REASON_LENGTH)} |")
    more = len(b["issues"]) - BACKLOG_ROWS
    return out + (["", f"{more} more not shown. `pm board --json` lists every issue."] if more > 0 else [])

def _render_lanes(lanes: list[dict], faults: list[str]) -> list[str]:
    out = ["", "## Lanes", *(f"- **ERROR** {' '.join(f.split())}." for f in faults)] if lanes or faults else []
    if not lanes:
        return out
    out += [*([""] if faults else []), "| lane | role | active | wall | limit | last call |", "|---|---|---|---|---|---|"]
    for r in lanes:
        limit = (f"{r['limit_minutes']} min" if r["limit_minutes"] else "none") + (" **OVER LIMIT**" if r["over_limit"] else "")
        out.append(f"| {_cell(r['lane'], 80)} | {_cell(r['role'], 20)} | {r['active_minutes']:.0f} min | {r['wall_minutes']:.0f} min | {limit} | {r['last_call_minutes_ago']:.0f} min ago |")
    return out

def render(b: dict) -> str:
    out = ["## Open PRs", "| repo | PR | title | tip | checks | verdict | next |", "|---|---|---|---|---|---|---|"]
    for r in b["prs"]:
        out.append(f"| {r['repo'].split('/')[-1]} | #{r['pr']} | {r['title']} | {r['sha']} | {r['checks']} | {r['verdict']} | {r['next']} |")
    if not b["prs"]:
        out.append("| – | – | no open PRs | | | | |")
    out += _render_backlog(b["backlog"]) + _render_lanes(b["lanes"], b["limit_faults"])
    out += ["", "## Owner asks (needs-owner)"] + ([f"- {a['repo'].split('/')[-1]}#{a['issue']} {a['title']} ({a['comments']} comments)" for a in b["owner_asks"]] or ["- none"])
    out += ["", f"## Queue ({len(b['queue'])} events)"] + [f"- {e['kind']} {e.get('repo','').split('/')[-1]}#{e.get('number', e.get('run',''))} {e.get('result', e.get('verdict',''))} {e.get('sha','')[:7]}" for e in b["queue"][:40]]
    return "\n".join(out) + "\n"
