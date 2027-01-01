#!/usr/bin/env python3
import os, sys
from pathlib import Path
from _common import PM_AGENTS, read, deny, cfg, lane_key, pm_role
from pmloop import clock
h = read(); c = cfg(h)
role = pm_role(h)
if role is None:
    sys.exit(0)
key = h.get("agent_id") or h.get("session_id") or "main"
cap = int(c["roles"].get(role, {}).get("max_tool_calls", 0) or 0)
d = Path(c["state_dir"]) / "toolcaps"; d.mkdir(parents=True, exist_ok=True); f = d / f"{key}.count"
n = int(f.read_text() or 0) + 1 if f.exists() else 1
f.write_text(str(n))
if role in PM_AGENTS.values() and (lane := lane_key(h)):
    agent = (h.get("agent_type") or os.environ["PM_LOOP_AGENT_TYPE"]).split(":")[-1]
    clock.touch(c, lane, role, lane if lane == os.environ.get(clock.ENV) else f"{agent}-{lane[:8]}")
if cap and n > cap:
    deny(f"tool-call cap reached for role {role} ({cap}). Write your final report now: what is done, what is not, the exact next command.")
sys.exit(0)
