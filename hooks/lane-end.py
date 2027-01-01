#!/usr/bin/env python3
import json, sys
from _common import read, cfg, pm_role
from pmloop import clock, worktree

h = read()
if pm_role(h) and h.get("agent_id"):
    clock.stop(cfg(h), h["agent_id"])
if pm_role(h) == "dev" and h.get("agent_id") and (tree := worktree.held_by(cfg(h), h["agent_id"])):
    if kept := worktree.finish(tree):
        print(json.dumps({"systemMessage": f"pm-loop: {kept}. Save that work, then remove it with `git worktree remove`."}))
sys.exit(0)
