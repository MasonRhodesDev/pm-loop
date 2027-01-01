from __future__ import annotations
import itertools, json, os, re, unittest
from unittest import mock

from pmloop import brief, config, gates, gh
from tests.test_worktree import REPO, REPO_ROOT, LaneRepoCase, git

TABLE = """[gates]
"web/**" = ["npm test", "npm run lint"]
".github/**" = ["bash ci/selftest.sh"]
"**/*.py" = ["npm test", "python3 -m unittest"]
"""
PUSH_TOOLS = ("mcp__plugin_pm-loop_gh-bot__push_branch", "mcp__another-server__push_branch")
LANE_HEADING = "## Checks before you push"
REVIEW_HEADING = "## Checks for the files of this PR"


class GateCase(LaneRepoCase):
    table = TABLE

    def setUp(self):
        super().setUp()
        if self.table:
            self.write(self.primary, ".pm-loop.toml", self.table)
            git(self.primary, "add", ".")
            git(self.primary, "commit", "-q", "-m", "table")
            git(self.primary, "push", "-q", "origin", "main", "main:feature")
        self.wt = self.tree()

    def write(self, tree, name, text="work\n"):
        (tree / name).parent.mkdir(parents=True, exist_ok=True)
        (tree / name).write_text(text)

    def change(self, tree, name):
        self.write(tree, name)
        self.commit(tree, name)

    def refusal(self, tool, tool_input, **kw):
        return self.hook(tool, tool_input, **kw).get("hookSpecificOutput", {}).get("permissionDecisionReason", "")

    def refused_push(self, tree=None, command="git push origin HEAD", **kw):
        return self.refusal("Bash", {"command": f"cd {tree or self.wt} && {command}"}, **kw)

    def ran(self, command, cwd=None, response=None, **kw):
        said = self.hook("Bash", {"command": command}, script="gate-record.py", cwd=cwd or self.wt,
                         tool_response={"stdout": "", "stderr": "", "interrupted": False, **(response or {})}, **kw)
        self.assertEqual(said, {})


class PushTest(GateCase):
    def test_every_push_waits_for_every_fitting_check(self):
        self.change(self.wt, "web/a.js")
        pushes = [lambda: self.refused_push(), *(lambda t=t: self.refusal(t, {"worktree": str(self.wt), "branch": "dev/1-x", "role": "dev"}) for t in PUSH_TOOLS)]
        for push in pushes:
            self.assertIn("`npm test`, `npm run lint`", push())
            self.assertNotIn("selftest", push())
        self.ran(f"cd {self.wt} && npm test", cwd=self.primary)
        for push in pushes:
            self.assertIn("`npm run lint`", push())
            self.assertNotIn("`npm test`", push())
        self.ran("npm run lint")
        for push in pushes:
            self.assertEqual(push(), "")

    def test_work_that_the_same_command_would_commit_is_checked(self):
        for state in ("untracked", "modified", "staged", "deleted"):
            with self.subTest(state=state):
                tree = self.tree()
                if state != "untracked":
                    self.change(tree, "web/a.js")
                    git(tree, "push", "-q", "-f", "origin", "HEAD:refs/heads/seed")
                    self.assertEqual(self.refused_push(tree, agent=state), "")
                self.write(tree, "web/a.js", "more\n")
                if state == "deleted":
                    (tree / "web" / "a.js").unlink()
                if state == "staged":
                    git(tree, "add", ".")
                self.assertIn("npm test", self.refused_push(tree, "git add -A && git commit -qm x && git push origin HEAD", agent=state))

    def test_files_outside_every_area_need_no_check(self):
        self.change(self.wt, "docs/a.txt")
        self.assertEqual(self.refused_push(), "")
        self.change(self.wt, "tool.py")
        self.assertIn("python3 -m unittest", self.refused_push())

    def test_a_run_in_another_worktree_does_not_count(self):
        other = self.tree()
        for tree in (self.wt, other):
            self.change(tree, ".github/a.yml")
        self.write(self.wt, ".github/.pm-loop.toml", TABLE)
        self.ran("bash ci/selftest.sh", cwd=other)
        self.ran("bash ci/selftest.sh", cwd=self.wt / ".github")
        self.assertIn("selftest", self.refused_push())
        self.assertEqual(self.refused_push(other, agent="a2"), "")

    def test_a_fix_lane_answers_only_for_its_own_commits(self):
        self.change(self.primary, "web/a.js")
        git(self.primary, "push", "-q", "origin", "HEAD:feature")
        fix = self.tree(7, "fix")
        self.change(fix, "docs/a.txt")
        self.assertEqual(self.refused_push(fix), "")
        self.change(fix, "web/b.js")
        self.assertIn("npm test", self.refused_push(fix))

    def test_the_outside_worktree_refusal_comes_first(self):
        self.change(self.wt, "web/a.js")
        self.assertIn("another lane owns", self.refused_push(self.primary))
        self.assertIn("share one stash", self.refused_push(command="git stash && git push"))

    def test_a_push_tool_that_names_no_worktree_is_judged_by_the_worktree_of_the_lane(self):
        self.change(self.wt, "web/a.js")
        self.assertIn("npm test", self.refused_push())
        self.assertIn("npm test", self.refusal(PUSH_TOOLS[1], {"branch": "dev/1-x"}))

    def test_a_headless_lane_is_gated(self):
        self.change(self.wt, "web/a.js")
        lane = {"agent": None, "agent_type": None, "cwd": self.wt, "env": {"PM_LOOP_AGENT_TYPE": "dev-lane", "PM_LOOP_LANE_WORKTREE": str(self.wt)}}
        self.assertIn("npm test", self.refusal("Bash", {"command": "git push"}, **lane))
        self.ran("npm test && npm run lint", **lane)
        self.assertEqual(self.refusal("Bash", {"command": "git push"}, **lane), "")

    def test_only_dev_lanes_are_gated_and_recorded(self):
        self.change(self.wt, "web/a.js")
        for agent_type in ("pm-loop:reviewer-light", "pm-loop:spike", "general-purpose", ""):
            with self.subTest(agent_type=agent_type):
                self.assertEqual(self.refused_push(agent_type=agent_type), "")
                self.assertEqual(self.refusal(PUSH_TOOLS[0], {"worktree": str(self.wt)}, agent_type=agent_type), "")
                self.ran("npm test && npm run lint", agent_type=agent_type)
        self.assertIn("`npm test`, `npm run lint`", self.refused_push())

    def test_an_unreadable_table_refuses_the_push_and_lets_the_lane_repair_it(self):
        for table, named in (('[gates]\n"web/**" = "npm test"\n', "web/**"), ("[gates\n", "not valid TOML")):
            with self.subTest(table=table):
                self.write(self.wt, ".pm-loop.toml", table)
                for cwd in (self.wt, self.primary):
                    self.assertIn(named, self.refused_push(cwd=cwd))
                    self.ran("npm test", cwd=cwd)
                    self.assertFalse(self.denied("Edit", {"file_path": str(self.wt / ".pm-loop.toml")}, cwd=cwd))


class NoTableTest(GateCase):
    table = None

    def test_nothing_changes_without_a_table(self):
        self.change(self.wt, "web/a.js")
        self.ran("npm test")
        self.assertEqual(self.refused_push(), "")
        self.assertEqual(self.refusal(PUSH_TOOLS[0], {"worktree": str(self.wt)}), "")
        self.assertEqual(self.refusal(PUSH_TOOLS[0], {"worktree": str(self.tmp / "missing")}), "")
        for text in (brief.dev(REPO, 1, self.cfg, tree=self.wt), brief.fix(REPO, 7, self.cfg, self.wt)):
            self.assertNotIn(LANE_HEADING, text)


class ConfinementOffTest(GateCase):
    def setUp(self):
        super().setUp()
        self.write(self.primary, ".pm-loop.toml", "[lanes]\ndeny_outside_worktree = false\n")
        self.change(self.wt, "web/a.js")

    def test_push_is_found_wherever_it_runs(self):
        t = self.wt
        for command in (f"cd {t} && git push", f"git -C {t} push", f"cd {t}/web && git push", f"cd {self.primary} && (cd {t} && git push)",
                        f"cd {t} && bash -c 'git push'", f"cd {t} && D=web; cd $D && git push", f"cd {t} && git stash && git push",
                        f"cd {t} && git commit -m $'it\\'s' && git push", f"cd {t} && eval \"$(pm git-env dev)\" && timeout 60 git push -u origin HEAD"):
            with self.subTest(command=command):
                self.assertIn("npm run lint", self.refusal("Bash", {"command": command}))

    def test_other_commands_stay_allowed(self):
        t = self.wt
        for command in ("git push", f"cd {t} && git stash push", f"cd {t} && git commit -m 'git push'", f"cd {t} && grep -rn 'git push' .", f"cd {t} && echo it's"):
            with self.subTest(command=command):
                self.assertEqual(self.refusal("Bash", {"command": command}), "")


class CountingTest(GateCase):
    numbers = itertools.count()
    COUNTS = (
        "{c}", "  {c}\n", "timeout 600 {c}", "timeout -k 5s --signal=KILL 10m {c}", "timeout --foreground -s TERM 1.5h {c}",
        "{c} >log", "{c}>log", "{c} > log 2>&1", "{c} 2>/dev/null", "{c} &>>log", '{c} >"$DIR"/"my log" 2>&1', "timeout 5 {c} 2>&1",
        "npm ci && {c}", "{c} && git add -A", "npm ci >log 2>&1 && timeout 5 {c} >>log && git commit -m \"a; b | c (d) #3\"",
        "npm ci && \\\n  {c}", "npm ci &&\n  {c}", 'eval "$(pm git-env dev)" && {c}', "git commit -m \"$(cat <<'X'\nit's a && b; c\nX\n)\" && {c}",
    )
    DOES_NOT_COUNT = (
        "{c} | tail", "{c} |& tail", "lint | {c}", "{c}; true", "{c};", "true; {c}", "{c} || true", "{c} &", "{c} && true &", "{c}\ntrue", "{c}\n>log", "true\n{c}",
        "{c} --bail", "{c} >log --bail", "CI=1 {c}", "echo {c}", "'{c}'", "! {c}", "timeout {c}", "timeout 5 echo {c}", "timeout --preserve-status 5 {c}",
        "{c} >log;true", "{c} >log&true", "{c} >log|cat", "{c} >$(true;false)", "{c}2>log", "{c} && lint ;>log && true", "({c})", "{c} && (lint; true)",
        "cd web && {c}", "pushd web && {c}", "{c} && cd web", "true '&&' {c}", "true \\&& {c}", "true # && {c}", 'echo "$(echo "a && {c} && b")"', "echo \"`echo \"a && {c} && b\"`\"",
        "bash <<'X'\ntrue && {c} && true\nX", "cat <<'X' ; true\ntrue && {c} && true\nX",
    )

    def not_counted(self, forms, run):
        checks = {form: f"check-{next(self.numbers)} --all" for form in forms}
        self.write(self.wt, ".pm-loop.toml", f"[gates]\n\"**\" = {json.dumps(list(checks.values()))}\n")
        for form, check in checks.items():
            run(form, check)
        missing = gates.missing(self.wt)
        return [form for form, check in checks.items() if check in missing]

    def test_command_forms(self):
        run = lambda form, check: self.ran(form.replace("{c}", check))
        self.assertEqual(self.not_counted(self.COUNTS, run), [])
        self.assertEqual(self.not_counted(self.DOES_NOT_COUNT, run), list(self.DOES_NOT_COUNT))

    def test_directory_prefix(self):
        prefixes = [f"cd {self.wt} && ", f"cd '{self.wt}' && ", f"cd {self.wt}; ", f"cd {self.wt}\ncd web && ", f"cd {self.wt}/web && ", f"cd {self.wt} || ", ""]
        (self.wt / "web").mkdir()
        run = lambda form, check: self.ran(form + check, cwd=self.primary)
        self.assertEqual(self.not_counted(prefixes, run), prefixes[2:])

    def test_a_run_whose_result_is_not_a_visible_zero_does_not_count(self):
        responses = [{"backgroundTaskId": "b1"}, {"interrupted": True}, {"returnCodeInterpretation": "Files differ"}]
        forms = [json.dumps(r) for r in responses]
        self.assertEqual(self.not_counted(forms, lambda form, check: self.ran(check, response=json.loads(form))), forms)
        run = lambda form, check: self.hook("Bash", {"command": check, "run_in_background": True}, script="gate-record.py", cwd=self.wt, tool_response={})
        self.assertEqual(self.not_counted(["background"], run), ["background"])

    def test_a_check_with_an_operator_must_run_alone(self):
        checks = ["cd web && npm test", "npm test | grep ok", "lint; build"]
        self.write(self.wt, ".pm-loop.toml", f"[gates]\n\"**\" = {json.dumps(checks)}\n")
        for check in checks:
            self.ran(f"true && {check}")
            self.ran(f"{check} && true")
        self.assertEqual(gates.missing(self.wt), checks)
        self.ran(checks[0])
        self.ran(f"cd {self.wt} && {checks[1]} >log 2>&1", cwd=self.primary)
        self.assertEqual(gates.missing(self.wt), checks[2:])
        self.ran(checks[2])
        self.assertEqual(gates.missing(self.wt), [])


class OutgoingTest(GateCase):
    def test_lists_unpushed_and_uncommitted_files_by_their_real_names(self):
        self.change(self.primary, "web/theirs.js")
        self.write(self.primary, "shared.txt", "theirs\n")
        self.commit_all(self.primary, "theirs")
        git(self.primary, "push", "-q", "origin", "main")
        self.write(self.wt, "shared.txt", "mine\n")
        self.commit_all(self.wt, "mine")
        git(self.wt, "push", "-q", "origin", "HEAD:refs/heads/mine")
        self.assertEqual(gates.outgoing(self.wt), [])
        git(self.wt, "fetch", "-q", "origin")
        with self.assertRaises(Exception):
            git(self.wt, "merge", "-q", "origin/main")
        self.write(self.wt, "shared.txt", "both\n")
        self.commit_all(self.wt, "merge")
        self.assertEqual(gates.outgoing(self.wt), ["shared.txt"])
        self.change(self.wt, "web/na\u00efve \u00e9.js")
        self.change(self.wt, "web/two\nlines.js")
        git(self.wt, "mv", "sub/file.txt", "sub/moved.txt")
        self.write(self.wt, "build/ignored")
        self.write(self.wt, "new \u00fc.txt")
        self.assertEqual(set(gates.outgoing(self.wt)),
                         {"shared.txt", "web/na\u00efve \u00e9.js", "web/two\nlines.js", "sub/file.txt", "sub/moved.txt", "new \u00fc.txt"})

    def commit_all(self, tree, message):
        git(tree, "add", "-A")
        git(tree, "commit", "-q", "-m", message)


class LaneBriefTest(GateCase):
    def test_lane_briefs_list_every_area_of_the_worktree(self):
        self.write(self.primary, ".pm-loop.toml", '[gates]\n"**" = ["from the wrong checkout"]\n')
        for text in (brief.dev(REPO, 1, config.load(self.primary), tree=self.wt), brief.fix(REPO, 7, config.load(self.primary), self.wt)):
            section = text.split(LANE_HEADING)[1].split("\n## ")[0]
            for line in ("- `web/**`: `npm test`, `npm run lint`", "- `.github/**`: `bash ci/selftest.sh`", "- `**/*.py`: `npm test`, `python3 -m unittest`"):
                self.assertIn(line, section.splitlines())
            self.assertIn(f"cd {self.wt} && <check>", section)
            self.assertIn("again after your last change", section)
            self.assertNotIn("wrong checkout", text)

    def test_a_lane_brief_names_the_fault_in_an_unreadable_table(self):
        self.write(self.wt, ".pm-loop.toml", '[gates]\n"web/**" = "npm test"\n')
        for text in (brief.dev(REPO, 1, self.cfg, tree=self.wt), brief.fix(REPO, 7, self.cfg, self.wt)):
            section = text.split(LANE_HEADING)[1].split("\n## ")[0]
            self.assertIn("web/**", section)
            self.assertIn("refuses every push", section)

    def test_a_brief_without_a_worktree_lists_no_checks(self):
        for text in (brief.dev(REPO, 1, config.load(self.primary)), brief.fix(REPO, 7, config.load(self.primary))):
            self.assertNotIn(LANE_HEADING, text)


class ReviewerBriefTest(unittest.TestCase):
    def reviewer(self, files, published):
        pr = {"title": "t", "headRefOid": "a" * 40, "url": "u", "files": [{"path": f} for f in files]}
        with mock.patch("pmloop.gh.pr_view", return_value=pr), mock.patch("pmloop.events.latest_verdict", return_value=None), \
             mock.patch.dict(os.environ, {"PM_LOOP_CONFIG": "/nonexistent.toml"}), mock.patch("pmloop.gh.run", side_effect=published):
            return brief.reviewer(REPO, 7, config.load(), tier="light")

    def test_lists_only_the_checks_that_fit_the_pull_request(self):
        text = self.reviewer(["web/a.js", "README.md"], [TABLE])
        section = text.split(REVIEW_HEADING)[1].split("\n## ")[0]
        self.assertEqual([l for l in section.splitlines() if l.startswith("- ")], ["- `npm test`", "- `npm run lint`"])
        self.assertIn("BLOCKED", section)

    def test_names_the_fault_in_an_unreadable_table(self):
        for table, named in (('[gates]\n"web/**" = "npm test"\n', "web/**"), ("[gates\n", "not valid TOML")):
            with self.subTest(table=table):
                self.assertIn(named, self.reviewer(["a.py"], [table]).split(REVIEW_HEADING)[1].split("\n## ")[0])

    def test_is_the_same_text_when_no_check_fits(self):
        without = self.reviewer(["README.md"], gh.GhError("gh: Not Found (HTTP 404)"))
        self.assertNotIn(REVIEW_HEADING, without)
        self.assertEqual(self.reviewer(["README.md"], [TABLE]), without)


class TableTest(unittest.TestCase):
    def test_fitting_checks_keep_their_order_and_appear_once(self):
        table = gates.parse(TABLE)
        for files, checks in (
            (["web/deep/er/a.js"], ["npm test", "npm run lint"]),
            (["tool.py"], ["npm test", "python3 -m unittest"]),
            (["web/tool.py", "web/a.js"], ["npm test", "npm run lint", "python3 -m unittest"]),
            ([".github/workflows/ci.yml"], ["bash ci/selftest.sh"]),
            (["website/a.js", "web.js", "README.md"], []),
            ([], []),
        ):
            with self.subTest(files=files):
                self.assertEqual(gates.fitting(table, files), checks)

    def test_no_table_is_empty(self):
        self.assertEqual(gates.parse("[merge]\nbase = 'main'\n"), {})

    def test_malformed_tables_are_refused_by_name(self):
        for value in ('"npm test"', "[]", '[""]', '["  "]', "[1]", '["npm test", ["x"]]', "true", "{a = ['x']}"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, re.escape("web/**")):
                gates.parse(f'[gates]\n"web/**" = {value}\n')
        for text in ("gates = 1\n", "[gates\n", "[gates]\nweb.x = ['a']\n"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                gates.parse(text)

    def test_published_table_is_read_from_the_default_branch(self):
        with mock.patch("pmloop.gh.run", return_value=TABLE) as run:
            self.assertEqual(gates.published(REPO)[".github/**"], ["bash ci/selftest.sh"])
        self.assertIn(f"repos/{REPO}/contents/.pm-loop.toml", run.call_args.args[0])
        self.assertNotIn("ref=", " ".join(run.call_args.args[0]))

    def test_only_a_missing_published_file_means_no_table(self):
        with mock.patch("pmloop.gh.run", side_effect=gh.GhError("gh api: gh: Not Found (HTTP 404)")):
            self.assertEqual(gates.published(REPO), {})
        with mock.patch("pmloop.gh.run", side_effect=gh.GhError("gh api: gh: Server Error (HTTP 502)")), self.assertRaises(gh.GhError):
            gates.published(REPO)


class RegistrationTest(unittest.TestCase):
    def scripts(self, event, tool):
        entries = json.loads((REPO_ROOT / "hooks" / "hooks.json").read_text())["hooks"][event]
        exact = lambda matcher: re.fullmatch(r"[\w|]+", matcher)
        fits = lambda matcher: tool in matcher.split("|") if exact(matcher) else re.search(matcher, tool)
        return [re.search(r"hooks/([\w-]+\.py)", hook["command"])[1] for e in entries if fits(e["matcher"]) for hook in e["hooks"]]

    def test_guard_sees_pushes_and_recorder_sees_bash(self):
        for tool in ("Bash", "Edit", *PUSH_TOOLS):
            self.assertEqual(self.scripts("PreToolUse", tool).count("lane-guard.py"), 1, tool)
        for tool in ("TodoWrite", "mcp__plugin_pm-loop_gh-bot__comment"):
            self.assertNotIn("lane-guard.py", self.scripts("PreToolUse", tool))
        self.assertEqual(self.scripts("PostToolUse", "Bash"), ["gate-record.py"])
        self.assertTrue(os.access(REPO_ROOT / "hooks" / "gate-record.py", os.X_OK))


if __name__ == "__main__":
    unittest.main()
