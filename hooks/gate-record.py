#!/usr/bin/env python3
import sys
from _common import read, pm_role
from _checks import counted
from pmloop import gates

NOT_A_PASS = ("backgroundTaskId", "interrupted", "returnCodeInterpretation")

h = read(); inp = h.get("tool_input") or {}; response = h.get("tool_response") or {}
if pm_role(h) == "dev" and h.get("tool_name") == "Bash" and not inp.get("run_in_background") and not any(response.get(k) for k in NOT_A_PASS):
    try:
        top, ran = counted(inp.get("command", ""), h.get("cwd"))
        if ran:
            gates.record(top, ran)
    except ValueError:
        pass
sys.exit(0)
