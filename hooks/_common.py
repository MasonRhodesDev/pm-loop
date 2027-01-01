import json, os, sys, tomllib
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pmloop import clock, config  # noqa: E402

def read():
    return json.load(sys.stdin)

def deny(reason):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}}))
    sys.exit(0)

PM_AGENTS = {"dev-lane": "dev", "reviewer-light": "review_light", "reviewer-adversarial": "review_adversarial", "spike": "spike"}

def in_subagent(h):
    return bool(h.get("agent_id") or h.get("agent_type"))

def pm_role(h):
    t = (h.get("agent_type") or "").split(":")[-1]
    if t in PM_AGENTS:
        return PM_AGENTS[t]
    if os.environ.get("PM_LOOP_AGENT_TYPE") in PM_AGENTS and not in_subagent(h):
        return PM_AGENTS[os.environ["PM_LOOP_AGENT_TYPE"]]
    if os.environ.get("PM_LOOP_TICK") and not in_subagent(h):
        return "pm"
    return None

def lane_key(h):
    return h.get("agent_id") or os.environ.get(clock.ENV) or h.get("session_id")

def cfg(h):
    try:
        return config.load(h.get("cwd"))
    except tomllib.TOMLDecodeError:
        return config.load()
