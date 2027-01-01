#!/usr/bin/env python3
import json, sys
from _common import PM_AGENTS, read, cfg
from pmloop import clock

h = read(); settings = cfg(h); ended = h.get("tool_response") or {}; agent = ended.get("agentType") or ""
if ended.get("status") == "completed" and (role := PM_AGENTS.get(agent.split(":")[-1])) and (spent := clock.take(settings, ended.get("agentId"))):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": f"pm-loop: lane {agent}: {clock.describe(spent, clock.limit(settings, role))}"}}))
sys.exit(0)
