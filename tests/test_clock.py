from __future__ import annotations
import json, os, re, subprocess, time, unittest
from pathlib import Path
from unittest import mock

from pmloop import board, brief, clock, config, lane, worktree
from tests import test_worktree
from tests.test_gates import PUSH_TOOLS, GateCase
from tests.test_worktree import REPO, REPO_ROOT, LaneRepoCase, git

AGENT_TYPES = {"dev": "pm-loop:dev-lane", "review_light": "pm-loop:reviewer-light", "review_adversarial": "pm-loop:reviewer-adversarial", "spike": "pm-loop:spike"}
DAY = 24 * 60


class Clocks:
    def refusal(self, tool, tool_input, **kw):
        return self.hook(tool, tool_input, **kw).get("hookSpecificOutput", {}).get("permissionDecisionReason", "")

    def calls(self, tool="Read", **kw):
        self.assertEqual(self.hook(tool, {}, script="tool-cap.py", **kw), {})

    def record(self, key="a1"):
        return self.tmp / "state" / "clocks" / f"{key}.json"

    def age(self, active, wall=None, key="a1", silent=0):
        started = json.loads(self.record(key).read_text())
        started["wall"] -= 60 * (active if wall is None else wall)
        started["monotonic"] -= 60 * active
        self.record(key).write_text(json.dumps(started))
        os.utime(self.record(key), (time.time() - 60 * silent,) * 2)

    def lane_of_age(self, active, wall=None, role="dev", key="a1", **kw):
        self.calls(agent=key, agent_type=AGENT_TYPES[role], **kw)
        self.age(active, wall, key)

    def lanes(self):
        return board.build({**config.load(), "repos": []}, use_state=False)["lanes"]


class LimitTest(Clocks, GateCase):
    OVER = "over its time limit"

    def test_sleep_does_not_count(self):
        self.lane_of_age(5, 25 * 60)
        self.assertEqual(self.refusal("Edit", {"file_path": str(self.wt / "shared.txt")}), "")
        self.assertEqual(self.refused_push(command="npm install"), "")

    def test_each_role_has_its_own_limit(self):
        for role, minutes in (("dev", 45), ("review_light", 10), ("review_adversarial", 30), ("spike", 60)):
            for active, refused in ((minutes - 1, False), (minutes + 5, True)):
                with self.subTest(role=role, active=active):
                    self.lane_of_age(active, active + 60, role, key=f"{role}-{active}")
                    said = [self.refusal(tool, given, agent=f"{role}-{active}", agent_type=AGENT_TYPES[role]) for tool, given in
                            (("Bash", {"command": f"cd {self.wt} && npm install"}), *((t, {"file_path": str(self.wt / "shared.txt")}) for t in ("Edit", "MultiEdit", "Write")),
                             ("NotebookEdit", {"notebook_path": str(self.wt / "a.ipynb")}))]
                    self.assertEqual([self.OVER in text for text in said], [refused] * 5)
                    if refused:
                        self.assertIn(f"active {active} min, wall {active + 60} min, limit {minutes} min", said[0])
                    (self.wt.parent / f"{self.wt.name}.owner").unlink(missing_ok=True)

    def test_refusal_tells_each_role_how_to_end(self):
        told = {}
        for role in AGENT_TYPES:
            self.lane_of_age(70, role=role, key=role)
            told[role] = self.refusal("Bash", {"command": "npm install"}, agent=role, agent_type=AGENT_TYPES[role])
        for part in ("Commit", "missing checks", "push", "as a draft", "what is not", "If a check fails, commit, stop and report"):
            self.assertIn(part, told["dev"])
        for role in ("review_light", "review_adversarial"):
            for part in ("only for what you checked", "what you did not check", "Never give CLEAR for an unfinished review", "post no verdict"):
                self.assertIn(part, told[role])
            self.assertEqual(told[role].count("CLEAR"), 1)
        self.assertIn("findings so far", told["spike"])

    def test_an_over_limit_lane_can_ship(self):
        self.lane_of_age(50)
        t = self.wt
        for command in (
            f"cd {t} && git status", f"git -C {t} status --short", f"cd {t} && git switch -c dev/1-x", f"cd {t} && git diff | head -50", f"cd {t} && ls; pwd\ntrue || cat shared.txt",
            f"cd {t} && git add -A && git commit -m \"feat: a; b | c > d && npm test\" && git push -u origin HEAD", f"cd {t} && git commit -m 'it is\n\nnpm test' && git push 2>&1 | tail -5",
            f"cd {t} && git commit -F - <<'EOF'\nfeat: it's (half) done\n\n$(npm test) and `npm test`\nEOF\ngit push", f"cd {t} && git commit -F - <<EOF\nplain text\nEOF",
            f"cd {t} && git add . && git commit -m \"$(cat <<'EOF'\nfeat: it's \"half\" done :)\n\n- a `b` $(c)\nEOF\n)\" && git push origin HEAD",
            f"cd {t} && eval \"$(pm git-env dev)\" && git commit -am x", f"cd {t} && timeout 60 git -c user.name=\"a b\" --no-pager push origin HEAD:$(git branch --show-current)",
            f"# ship it\ncd {t}\ngit add -A # everything\ngit commit -qm x", f"cd {t} && git add -A \\\n  && git commit -m x", f"cd {t} && git fetch -q >/dev/null 2>&1; git log --oneline | wc -l",
            f"cd {t} && git rm --cached -rq secret.txt && git commit --amend --no-edit", f"cd {t} && git rm -r --cached -- 'a b' --odd", f"cd {t} && git restore --staged shared.txt", f"cd {t} && git restore --source=HEAD~1 --staged -- .", f"git -C {t} restore -S -sHEAD~1 a",
            f"cd {t} && git -c commit.gpgsign=false -c color.ui=never commit -m 'use --output=x and -c a.b=c'", f"cd {t} && git push origin HEAD:fix--edge",
            f"cd {t} && docker rm -f web-1 2>/dev/null || true; docker stop db-1; docker network rm net-1 && docker volume rm vol-1", f"cd {t} && echo \"at $(git rev-parse HEAD)\" && printf '%s' a | grep -c a",
        ):
            with self.subTest(command=command):
                self.assertEqual(self.refusal("Bash", {"command": command}, cwd=t), "")
        for tool in PUSH_TOOLS:
            self.assertEqual(self.refusal(tool, {"worktree": str(t)}), "")

    def test_an_over_limit_lane_cannot_continue_the_work(self):
        self.lane_of_age(50)
        for command in (
            "npm install", "python3 -m unittest tests.test_x", "make", "sed -i s/a/b/ shared.txt", "tee a", "bash -c 'git push'", "sh run.sh", "docker run x", "docker ps", "docker exec a npm start", "pm watch pr o/r 1",
            "git add -A && npm start", "git status; npm start", "git status || npm start", "git status\nnpm start", "git log | sh", "git push & npm start", "(npm start)", "timeout 60 npm start", "A=1 npm start",
            "echo x > a", "echo x >> a", "git diff > /tmp/a", "git log 2>a", "cat > a <<'EOF'\nx\nEOF", "echo x >/dev/null/../a", "git diff --output=a", "echo x &> a",
            "git rm secret.txt", "git rm -f secret.txt", "git rm -- --cached", "git restore shared.txt", "git restore --staged --worktree shared.txt", "git restore -SW shared.txt", "git restore --staged --work shared.txt", "git restore --staged '-W' shared.txt", "git restore -- --staged",
            "git restore --staged {a,--worktree}", "git restore --staged a$IFS--worktree", "git restore --staged --source -- --worktree a", "git restore --staged $(echo --worktree) a", "git rm --cached {a,--no-cached}",
            "git diff $(echo --output=a)", "git log \"$(echo --output=x)\"", "git log --grep -- --output=x", "git push --exe x origin",
            "git -c core.fsmonitor='touch x' status", "git -c core.sshCommand=x fetch origin", "git -c diff.external=x diff", "git -c core.editor=x commit", "git -c core.hooksPath=/tmp/h commit -m x", "git --exec-path=/tmp/x status", "git --config-env=core.editor=X commit",
            "git fetch --upload-pack=x origin", "git fetch --uplo x origin", "git push --receive-pack=x origin", "git push --exec=x origin", "git log '--output=x'", "git log --outpu=x", "git diff --ou=x", "git diff --o\\utput=x", "git show \"--output\" x", "git", "git -C",
            "git commit -m \"$(npm start)\"", "git commit -m \"`npm start`\"", "echo $(npm start)", "git commit -F - <<EOF\n$(npm start)\nEOF", "cat <(npm start)", "echo \"<<EOF\"\nnpm start\nEOF",
            "echo a # it's\nnpm start", "eval \"$(npm start)\"", "eval \"$(pm git-env dev)\" npm start", "git rebase main", "git -C status rebase main", "git commit -m \"x", "docker rm $(docker create x)",
        ):
            with self.subTest(command=command):
                self.assertIn(self.OVER, self.refused_push(command=command))

    def test_missing_checks_run_over_the_limit_and_the_push_still_waits_for_them(self):
        self.change(self.wt, "web/a.js")
        self.lane_of_age(50)
        self.assertIn("`npm test`, `npm run lint`", self.refused_push())
        for command in ("timeout 600 npm test", "git add -A && npm run lint >/tmp/log 2>&1", "git commit --allow-empty -qm 'npm test' && npm test && npm run lint", "npm test"):
            with self.subTest(command=command):
                self.assertEqual(self.refused_push(command=command), "")
        for command in ("npm test --fix", "npm test && npm test --fix", "npm test && npm install", "npm test | tail", "npm test; true", "cd web && npm test", "npm run build", "echo \"$(npm test)\""):
            with self.subTest(command=command):
                self.assertIn(self.OVER, self.refused_push(command=command))
        self.ran(f"cd {self.wt} && npm test && npm run lint")
        self.assertEqual(self.refused_push(), "")

    def test_only_a_dev_lane_may_run_the_checks_over_the_limit(self):
        for role in ("review_light", "spike"):
            self.lane_of_age(70, role=role, key=role)
            self.assertIn(self.OVER, self.refused_push(command="npm test", agent=role, agent_type=AGENT_TYPES[role]))

    def test_an_unreadable_table_does_not_open_the_limit(self):
        self.write(self.wt, ".pm-loop.toml", "[gates]\n\"web/**\" = 1\n")
        self.lane_of_age(50)
        self.assertIn(self.OVER, self.refused_push(command="npm test"))
        self.assertEqual(self.refused_push(command="git commit -am x"), "")

    def test_only_the_scratch_directory_of_the_lane_stays_writable(self):
        other = self.tree(2)
        self.assertEqual(self.refused_push(command="git status"), "")
        self.lane_of_age(50)
        body = worktree.scratch(self.wt) / "body.txt"
        self.assertEqual(self.refusal("Write", {"file_path": str(body)}), "")
        self.assertEqual(self.refusal("Edit", {"file_path": str(body)}), "")
        for path in (self.wt / "a", worktree.scratch(self.wt) / ".." / "a", worktree.scratch(other) / "a"):
            said = self.refusal("Write", {"file_path": str(path)})
            self.assertIn(self.OVER, said)
            self.assertIn(str(worktree.scratch(self.wt)), said)

    def test_the_other_rules_stay_in_force_over_the_limit(self):
        self.lane_of_age(50)
        self.assertIn("another lane owns", self.refusal("Bash", {"command": f"cd {self.primary} && git status"}))
        self.assertEqual(self.refused_push(command="git status"), "")
        self.assertIn("would run outside", self.refused_push(command=f"git -C {self.primary} commit -m x"))
        self.assertIn("never spawn", self.refusal("Agent", {}))

    def test_the_limit_can_be_changed_or_turned_off(self):
        self.lane_of_age(500)
        edit = ("Edit", {"file_path": str(self.wt / "shared.txt")})
        for value, refused in (("0", False), ('"0"', False), ("0.5", True), ("600", False), ("499", True)):
            with self.subTest(value=value):
                self.write(self.primary, ".pm-loop.toml", f"[roles.dev]\nmax_wall_minutes = {value}\n")
                self.assertEqual(self.OVER in self.refusal(*edit), refused)
        for value, refused in (("0", False), ("", False), ("600", False), ("499", True)):
            with self.subTest(env=value):
                self.assertEqual(self.OVER in self.refusal(*edit, env={"PM_LOOP__ROLES__DEV__MAX_WALL_MINUTES": value}), refused)

    def test_a_limit_that_is_no_number_limits_nothing(self):
        self.lane_of_age(500)
        for value in ('"12m"', "[1]", "nan", "inf", "true"):
            with self.subTest(value=value):
                self.write(self.primary, ".pm-loop.toml", f"[roles.dev]\nmax_wall_minutes = {value}\n")
                for command in ("git status", "npm install"):
                    self.assertEqual(self.refused_push(command=command), "")
        self.assertEqual(self.refused_push(command="npm install", env={"PM_LOOP__ROLES__DEV__MAX_WALL_MINUTES": "true"}), "")

    def test_a_file_can_be_taken_out_of_the_commit_over_the_limit(self):
        for command in ("git rm --cached secret.txt", "git restore --staged secret.txt"):
            with self.subTest(command=command):
                self.write(self.wt, "secret.txt")
                git(self.wt, "add", "secret.txt")
                self.lane_of_age(50)
                self.assertEqual(self.refused_push(command=command), "")
                subprocess.run(command.split(), cwd=self.wt, check=True, capture_output=True)
                self.assertEqual(git(self.wt, "diff", "--cached", "--name-only").strip(), "")
                self.assertTrue((self.wt / "secret.txt").exists())

    def test_a_headless_lane_is_limited_by_the_clock_of_its_launch(self):
        kw = {"agent": None, "agent_type": None, "cwd": self.wt, "session_id": "s1",
              "env": {"PM_LOOP_AGENT_TYPE": "dev-lane", "PM_LOOP_LANE_WORKTREE": str(self.wt), "PM_LOOP_LANE_ID": "dev-r-1-1"}}
        clock.touch(self.cfg, "dev-r-1-1", "dev", "dev-r-1-1")
        self.age(50, key="dev-r-1-1")
        self.calls(**kw)
        self.assertIn(self.OVER, self.refusal("Bash", {"command": "npm install"}, **kw))
        self.assertEqual(self.refusal("Bash", {"command": "git commit -am x"}, **kw), "")
        self.assertEqual(self.refusal("Write", {"file_path": str(worktree.scratch(self.wt) / "body")}, **kw), "")
        self.assertEqual([p.name for p in self.record().parent.iterdir()], ["dev-r-1-1.json"])

    def test_a_lane_without_a_lane_id_is_known_by_its_session(self):
        kw = {"agent": None, "agent_type": None, "session_id": "s1", "env": {"PM_LOOP_AGENT_TYPE": "reviewer-light"}}
        self.calls(**kw)
        self.age(11, key="s1")
        self.assertIn(self.OVER, self.refusal("Bash", {"command": "npm test"}, **kw))

    def test_the_pm_and_other_agents_have_no_clock(self):
        pm = {"agent": None, "agent_type": None, "session_id": "s1", "env": {"PM_LOOP_TICK": "1"}}
        for kw in (pm, {**pm, "env": {}}, {"agent_type": "general-purpose"}, {"agent_type": "", "session_id": "s1"}):
            with self.subTest(kw=kw):
                self.calls(**kw)
                self.assertFalse(self.record().parent.exists())
                self.assertEqual(self.refusal("Bash", {"command": "npm install"}, **kw), "")


class ClockTest(Clocks, LaneRepoCase):
    def test_the_first_call_of_any_tool_starts_the_clock_and_later_calls_keep_it(self):
        for role, agent_type in AGENT_TYPES.items():
            self.calls("mcp__x__y", agent=role, agent_type=agent_type)
        self.assertEqual({(r["lane"], r["role"]) for r in self.lanes()},
                         {("dev-lane-dev", "dev"), ("reviewer-light-review_l", "review_light"), ("reviewer-adversarial-review_a", "review_adversarial"), ("spike-spike", "spike")})
        self.age(20, 30, "dev", silent=15)
        self.assertEqual(self.lanes()[0]["last_call_minutes_ago"], 15)
        self.calls(agent="dev")
        row = self.lanes()[0]
        self.assertEqual((row["active_minutes"], row["wall_minutes"], row["last_call_minutes_ago"]), (20, 30, 0))

    def test_elapsed_time(self):
        for now, started, expected in (
            ((9000, 9000), (3000, 3000), (100, 100)),
            ((90000, 3300), (0, 3000), (5, 1500)),
            ((9000, 600), (3000, 50000), (10, 100)),
            ((9000, 9000), (8400, -3000), (10, 10)),
            ((9000, 9000), (9600, 3000), (0, 0)),
        ):
            with self.subTest(now=now, started=started), mock.patch("pmloop.clock.time") as fake:
                fake.time.return_value, fake.monotonic.return_value = now
                self.assertEqual(clock.Clock("dev", "x", *started, 0).elapsed(), expected)

    def test_a_damaged_record_starts_again_at_the_next_call(self):
        wt = self.tree()
        for text in ("", "{", "[]", "{}", "null", '{"role": "dev", "name": "x", "wall": [], "monotonic": 0}', "\ud800"):
            with self.subTest(text=text):
                self.calls()
                self.age(50)
                self.record().write_bytes(text.encode("utf-8", "surrogatepass"))
                self.assertEqual(self.lanes(), [])
                self.assertEqual(self.refusal("Bash", {"command": f"cd {wt} && npm install"}), "")
                self.calls()
                self.assertEqual([r["active_minutes"] for r in self.lanes()], [0])

    def test_a_key_cannot_leave_the_directory(self):
        for key in ("../x", "/tmp/x", "..", ".", "", "a/b", "a\n", "a\0", "a" * 300, None):
            with self.subTest(key=key):
                clock.touch(self.cfg, key, "dev", "x")
                clock.stop(self.cfg, key)
                self.assertIsNone(clock.spent(self.cfg, key))
                self.assertIsNone(clock.take(self.cfg, key))
        self.assertFalse(self.record().parent.exists())

    def test_a_new_clock_removes_the_files_of_lanes_that_are_long_gone(self):
        ages = {"old": 31, "ended": 31, "recent": 29}
        for key in ages:
            self.calls(agent=key)
        for key, days in ages.items():
            self.age(1, key=key, silent=days * DAY)
        self.record("ended").rename(self.record("ended").with_suffix(".ended"))
        self.calls(agent="new")
        self.assertEqual({p.name for p in self.record().parent.iterdir()}, {"recent.json", "new.json"})


class ReportTest(Clocks, LaneRepoCase):
    def ends(self, agent="a1", agent_type="pm-loop:dev-lane"):
        return self.hook(None, {}, script="lane-end.py", agent=agent, agent_type=agent_type)

    def returns(self, agent="a1", agent_type="pm-loop:dev-lane", status="completed"):
        said = self.hook("Agent", {"prompt": "x"}, script="lane-report.py", agent=None, agent_type=None,
                         tool_response={"status": status, "agentId": agent, "agentType": agent_type, "content": []})
        return said.get("hookSpecificOutput", {})

    def test_the_pm_gets_active_and_wall_time_of_a_foreground_lane(self):
        for role, minutes in (("dev", 45), ("review_light", 10), ("spike", 60)):
            with self.subTest(role=role):
                self.lane_of_age(12, 90, role)
                self.ends(agent_type=AGENT_TYPES[role])
                said = self.returns(agent_type=AGENT_TYPES[role])
                self.assertEqual(said["hookEventName"], "PostToolUse")
                self.assertIn(f"lane {AGENT_TYPES[role]}: active 12 min, wall 90 min, limit {minutes} min", said["additionalContext"])
                self.assertEqual(list(self.record().parent.iterdir()), [])
                self.assertEqual(self.returns(agent_type=AGENT_TYPES[role]), {})

    def test_a_lane_without_a_limit_is_still_reported(self):
        (self.primary / ".pm-loop.toml").write_text("[roles.dev]\nmax_wall_minutes = 0\n")
        self.lane_of_age(12)
        self.ends()
        self.assertIn("limit none", self.returns()["additionalContext"])

    def test_a_lane_whose_limit_is_no_number_is_still_reported(self):
        (self.primary / ".pm-loop.toml").write_text("[roles.dev]\nmax_wall_minutes = \"12m\"\n")
        self.lane_of_age(12)
        self.ends()
        self.assertIn("active 12 min, wall 12 min, limit none (roles.dev.max_wall_minutes must be a number of minutes, not '12m'", self.returns()["additionalContext"])

    def test_a_background_lane_runs_on_after_its_launch_and_leaves_the_board_when_it_ends(self):
        for role, agent_type in AGENT_TYPES.items():
            with self.subTest(role=role):
                self.lane_of_age(5, role=role)
                self.assertEqual(self.returns(agent_type=agent_type, status="async_launched"), {})
                self.assertEqual(len(self.lanes()), 1)
                self.ends(agent_type=agent_type)
                self.assertEqual(self.lanes(), [])

    def test_a_resumed_lane_gets_a_new_clock(self):
        self.lane_of_age(50)
        self.ends()
        self.calls()
        self.assertEqual([r["active_minutes"] for r in self.lanes()], [0])
        self.ends()
        self.assertIn("active 0 min", self.returns()["additionalContext"])

    def test_other_agents_and_lanes_without_a_call_are_not_reported(self):
        self.lane_of_age(5)
        self.assertEqual(self.returns(agent_type="general-purpose"), {})
        self.assertEqual(self.returns(agent="a2"), {})
        self.assertEqual(self.returns(agent="../clocks/a1"), {})
        self.assertEqual(len(self.lanes()), 1)

    def test_hooks_are_registered(self):
        hooks = json.loads((REPO_ROOT / "hooks" / "hooks.json").read_text())["hooks"]
        scripts = lambda event, matcher: [h["command"].split("/")[-1] for e in hooks[event] if e["matcher"] == matcher for h in e["hooks"]]
        self.assertEqual(scripts("PostToolUse", "Agent"), ["lane-report.py"])
        self.assertIn("tool-cap.py", scripts("PreToolUse", ".*"))
        self.assertTrue(os.access(REPO_ROOT / "hooks" / "lane-report.py", os.X_OK))


class HeadlessReportTest(Clocks, LaneRepoCase):
    run_lane = test_worktree.HeadlessTest.run_lane

    def lane_that_took(self, script, active=7, wall=90, kind="dev"):
        touch = clock.touch
        def started_earlier(cfg, key, role, name):
            touch(cfg, key, role, name)
            self.age(active, wall, key)
        with mock.patch("pmloop.clock.touch", started_earlier):
            return self.run_lane(kind, script)

    def test_the_end_of_a_lane_reports_active_and_wall_time(self):
        for script, rc in (("echo '{\"result\":\"shipped\"}'\n", 0), ("echo broken; exit 3\n", 3)):
            with self.subTest(rc=rc):
                call, meta = self.lane_that_took(script)
                self.assertEqual(call.kwargs["env"]["PM_LOOP_LANE_ID"], meta["id"])
                self.assertEqual((meta["rc"], meta["active_minutes"], meta["wall_minutes"]), (rc, 7, 90))
                self.assertIn("\nTime: active 7 min, wall 90 min, limit 45 min.", json.loads((self.tmp / "state" / "queue.jsonl").read_text().splitlines()[-1])["summary"])
                self.assertEqual(self.lanes(), [])

    def test_a_lane_whose_limit_is_no_number_starts_and_reports_its_end(self):
        self.cfg["roles"]["dev"]["max_wall_minutes"] = "12m"
        with mock.patch.dict(os.environ, {"PM_LOOP__ROLES__DEV__MAX_WALL_MINUTES": "12m"}):
            self.lane_that_took("echo '{\"result\":\"shipped\"}'\n")
        event = json.loads((self.tmp / "state" / "queue.jsonl").read_text().splitlines()[-1])
        self.assertEqual(event["kind"], "lane_done")
        self.assertIn("limit none (roles.dev.max_wall_minutes", event["summary"])

    def test_a_lane_that_cannot_run_leaves_no_clock(self):
        self.cfg["claude"]["bin"] = str(self.tmp / "missing")
        _, call = self.launch("dev")
        self.assertEqual(len(self.lanes()), 1)
        ended = subprocess.run(call.args[0], cwd=call.kwargs["cwd"], env=call.kwargs["env"], capture_output=True, text=True)
        self.assertIn("FileNotFoundError", ended.stderr)
        self.assertEqual(self.lanes(), [])

    def launch(self, kind):
        with mock.patch("shutil.which", return_value=None), mock.patch("pmloop.lane.subprocess") as processes:
            processes.Popen.return_value.pid = 1
            return lane.start(kind, REPO, 1, self.cfg), processes.Popen.call_args

    def test_a_running_lane_is_on_the_board_under_its_id(self):
        started, _ = self.launch("spike")
        self.assertEqual([(r["lane"], r["role"], r["limit_minutes"]) for r in self.lanes()], [(started["lane"], "spike", 60)])
        prompt = Path(self.cfg["state_dir"], "lanes", f"{started['lane']}.prompt.md").read_text()
        self.assertIn("60 minutes of active time", prompt)
        self.assertIn("findings so far", prompt)


class BoardTest(Clocks, LaneRepoCase):
    def section(self):
        text = board.render(board.build({**config.load(self.primary), "repos": []}, use_state=False))
        return text.split("\n## Lanes\n")[1].split("\n## ")[0].splitlines()[2:] if "\n## Lanes\n" in text else None

    def test_lists_running_lanes_with_their_limit(self):
        self.assertIsNone(self.section())
        self.lane_of_age(50, 200, key="a1b2c3d4e5f6")
        self.lane_of_age(50, 100, "spike", key="b1")
        self.age(0, key="b1", silent=7)
        self.assertEqual([l for l in self.section() if l], [
            "| dev-lane-a1b2c3d4 | dev | 50 min | 200 min | 45 min **OVER LIMIT** | 0 min ago |",
            "| spike-b1 | spike | 50 min | 100 min | 60 min | 7 min ago |",
        ])
        (self.primary / ".pm-loop.toml").write_text("[roles.dev]\nmax_wall_minutes = 0\n")
        self.assertIn("| dev-lane-a1b2c3d4 | dev | 50 min | 200 min | none | 0 min ago |", self.section())

    def test_prints_a_limit_that_is_no_number_and_goes_on(self):
        (self.primary / ".pm-loop.toml").write_text("[roles.dev]\nmax_wall_minutes = \"12m\"\n")
        error = "- **ERROR** roles.dev.max_wall_minutes must be a number of minutes, not '12m'. Until it is repaired, this role has no time limit."
        whole = lambda: board.render(board.build({**config.load(self.primary), "repos": []}, use_state=False)).splitlines()
        self.assertIn(error, whole())
        self.lane_of_age(50, 200)
        self.lane_of_age(70, 100, "spike", key="b1")
        for line in (error, "| dev-lane-a1 | dev | 50 min | 200 min | none | 0 min ago |", "| spike-b1 | spike | 70 min | 100 min | 60 min **OVER LIMIT** | 0 min ago |", "## Queue (0 events)"):
            self.assertIn(line, whole())

    def test_leaves_out_silent_and_damaged_lanes(self):
        for key, silent in (("a1", DAY + 1), ("a2", DAY - 1), ("a3", 0)):
            self.lane_of_age(5, 3 * DAY, key=key)
            self.age(0, key=key, silent=silent)
        self.record("a3").write_text("{")
        self.assertEqual([r["lane"] for r in self.lanes()], ["dev-lane-a2"])

    def test_sits_between_the_backlog_and_the_owner_asks(self):
        self.calls()
        headings = re.findall(r"^## (\w+)", board.render(board.build({**self.cfg, "repos": []}, use_state=False)), re.M)
        self.assertEqual(headings, ["Open", "Backlog", "Lanes", "Owner", "Queue"])


class BriefTest(LaneRepoCase):
    def briefs(self, **limits):
        cfg = config.load()
        for role, minutes in limits.items():
            cfg["roles"][role]["max_wall_minutes"] = minutes
        pr = {"title": "t", "headRefOid": "a" * 40, "url": "u", "files": []}
        with mock.patch("pmloop.gates.published", return_value={}), mock.patch("pmloop.gh.pr_view", return_value=pr), mock.patch("pmloop.review.needed", return_value={}):
            reviews = [brief.reviewer(REPO, 7, cfg, tier) for tier in ("light", "adversarial")]
        return [brief.dev(REPO, 1, cfg, tree=self.tmp / "missing"), brief.fix(REPO, 7, cfg), *reviews]

    def test_each_brief_names_the_limit_of_its_role(self):
        briefs = self.briefs(dev=40, review_light="9")
        for text, minutes in zip(briefs, (40, 40, 9, 30)):
            rule = next(l for l in text.split("## Lane rules")[1].split("\n## ")[0].splitlines() if "active time" in l)
            self.assertIn(f"{minutes} minutes of active time", rule)
            self.assertIn("sleeps does not count", rule)
        for text in briefs[:2]:
            self.assertIn("as a draft", text)
        for text in briefs[2:]:
            self.assertIn("Never give CLEAR for an unfinished review", text)

    def test_a_brief_without_a_limit_says_nothing(self):
        for text in self.briefs(dev=0, review_light="0", review_adversarial=None):
            self.assertNotIn("active time", text)
            self.assertNotIn("Time limit", text)

    def test_doctrine_tells_the_pm_what_to_do_with_a_lane_over_its_limit(self):
        doctrine = brief.pm(config.load(), "## Open PRs\n", "").split("## Doctrine\n")[1].split("## Open PRs")[0]
        rule = next(l for l in doctrine.splitlines() if l.startswith("- Time limits:"))
        for part in ("ship what you have", "SendMessage", "never start a second lane", "tell the operator", "never kill it"):
            self.assertIn(part, rule)


if __name__ == "__main__":
    unittest.main()
