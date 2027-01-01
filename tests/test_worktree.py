from __future__ import annotations
import json, os, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

from pmloop import brief, cli, config, lane, worktree

REPO_ROOT = Path(__file__).resolve().parents[1]
REPO = "o/r"


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout.strip()


class LaneRepoCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        origin = self.tmp / "remotes" / f"{REPO}.git"
        origin.mkdir(parents=True)
        git(origin, "init", "-q", "--bare", "-b", "main")
        gitconfig = self.tmp / "gitconfig"
        gitconfig.write_text(
            "[user]\n\tname = lane\n\temail = lane@example.com\n"
            f'[url "file://{self.tmp}/remotes/"]\n\tinsteadOf = https://github.com/\n'
        )
        env = {k: v for k, v in os.environ.items() if not k.startswith(("PM_LOOP", "GIT_"))}
        env |= {"GIT_CONFIG_GLOBAL": str(gitconfig), "GIT_CONFIG_SYSTEM": os.devnull, "PM_LOOP_CONFIG": "/nonexistent.toml",
                "PM_LOOP__STATE_DIR": str(self.tmp / "state")}
        patched = mock.patch.dict(os.environ, env, clear=True)
        patched.start()
        self.addCleanup(patched.stop)
        self.primary = self.tmp / "primary"
        git(self.tmp, "clone", "-q", f"https://github.com/{REPO}.git", str(self.primary))
        git(self.primary, "checkout", "-q", "-B", "main")
        (self.primary / "shared.txt").write_text("one\n")
        (self.primary / "sub").mkdir()
        (self.primary / "sub" / "file.txt").write_text("one\n")
        (self.primary / ".gitignore").write_text("build/\n")
        git(self.primary, "add", ".")
        git(self.primary, "commit", "-q", "-m", "first")
        git(self.primary, "push", "-q", "origin", "main", "main:feature")
        self.cfg = config.load()
        gh = mock.patch("pmloop.gh.run")
        self.gh_run = gh.start()
        self.pull_request()
        self.addCleanup(gh.stop)

    def pull_request(self, branch="feature", fork=False):
        self.gh_run.return_value = json.dumps({"title": "t", "body": "b", "headRefName": branch, "isCrossRepository": fork, "headRefOid": "a" * 40,
                                               "url": "u", "comments": [], "reviews": []})

    def tree(self, number=1, kind="dev"):
        return worktree.create(self.cfg, kind, REPO, number)

    def at(self, clock):
        return mock.patch.dict(os.environ, {"GIT_COMMITTER_DATE": f"2026-01-01T{clock}:00Z"})

    def commit(self, tree, name="new.txt"):
        (tree / name).write_text("work\n")
        git(tree, "add", name)
        git(tree, "commit", "-q", "-m", name)

    def hook(self, tool, tool_input, agent="a1", cwd=None, agent_type="pm-loop:dev-lane", script="lane-guard.py", env=None, **extra):
        payload = {"agent_type": agent_type, "agent_id": agent, "tool_name": tool, "tool_input": tool_input, "cwd": str(cwd or self.primary), **extra}
        p = subprocess.run([sys.executable, str(REPO_ROOT / "hooks" / script)], input=json.dumps(payload), capture_output=True, text=True,
                           env={**os.environ, **(env or {})}, timeout=30)
        self.assertEqual((p.returncode, p.stderr), (0, ""))
        return json.loads(p.stdout) if p.stdout.strip() else {}

    def denied(self, tool, tool_input, **kw):
        return self.hook(tool, tool_input, **kw).get("hookSpecificOutput", {}).get("permissionDecision") == "deny"

    def bash_denied(self, command, **kw):
        return self.denied("Bash", {"command": command}, **kw)


class CreateTest(LaneRepoCase):
    def test_two_issues_get_different_worktrees_and_edits_stay_apart(self):
        a, b = self.tree(1), self.tree(2)
        self.assertNotEqual(a, b)
        (a / "shared.txt").write_text("lane one\n")
        git(b, "switch", "-q", "-c", "dev/2-b")
        self.assertEqual((b / "shared.txt").read_text(), "one\n")
        self.assertEqual((a / "shared.txt").read_text(), "lane one\n")
        self.assertEqual(git(a, "branch", "--show-current"), "")
        self.assertEqual((self.primary / "shared.txt").read_text(), "one\n")

    def test_same_issue_twice_gets_different_worktrees(self):
        self.assertNotEqual(self.tree(1), self.tree(1))

    def test_worktree_starts_at_the_current_base(self):
        self.tree(1)
        self.commit(self.primary)
        git(self.primary, "push", "-q", "origin", "main")
        self.assertEqual(git(self.tree(2), "rev-parse", "HEAD"), git(self.primary, "rev-parse", "HEAD"))

    def test_fix_worktree_starts_at_the_pull_request_branch(self):
        git(self.primary, "switch", "-q", "-c", "local")
        self.commit(self.primary)
        git(self.primary, "push", "-q", "origin", "local:feature")
        self.assertEqual(git(self.tree(7, "fix"), "rev-parse", "HEAD"), git(self.primary, "rev-parse", "local"))

    def test_fix_lane_refused_when_its_push_would_miss_the_pull_request_or_hit_the_base(self):
        for branch, fork in (("main", True), ("feature", True), ("main", False)):
            self.pull_request(branch, fork)
            for start in (lambda: cli.main(["--repo-dir", str(self.primary), "brief", "fix", REPO, "7"]),
                          lambda: lane.start("fix", REPO, 7, self.cfg),
                          lambda: brief.fix(REPO, 7, self.cfg)):
                with self.subTest(branch=branch, fork=fork), mock.patch("builtins.print") as out, mock.patch("pmloop.lane.subprocess"):
                    with self.assertRaisesRegex(Exception, "#7"):
                        start()
                    out.assert_not_called()
        self.assertFalse(worktree.root(self.cfg).exists())

    def test_fix_brief_pushes_to_the_pull_request_branch(self):
        self.assertIn("git push origin HEAD:feature", brief.fix(REPO, 7, self.cfg, self.tree(7, "fix")))

    def test_brief_command_names_a_worktree_that_exists(self):
        seen = []
        for number in ("1", "2"):
            with mock.patch("builtins.print") as out:
                cli.main(["--repo-dir", str(self.primary), "brief", "dev", REPO, number])
            text = out.call_args.args[0]
            tree = next(p for p in worktree.root(self.cfg).iterdir() if p.is_dir() and (p / ".git").exists() and p not in seen)
            self.assertIn(f"cd {tree} &&", text)
            seen.append(tree)
        self.assertEqual(len(set(seen)), 2)

    def test_brief_without_a_worktree_is_unchanged_for_a_spike(self):
        self.assertNotIn("## Worktree", brief.dev(REPO, 1, self.cfg))


class HeadlessTest(LaneRepoCase):
    def run_lane(self, kind, script):
        fake = self.tmp / "claude"
        fake.write_text("#!/bin/sh\ncat >/dev/null\n" + script)
        fake.chmod(0o755)
        self.cfg["claude"]["bin"] = str(fake)
        with mock.patch("shutil.which", return_value=None), mock.patch("pmloop.lane.subprocess") as processes:
            processes.Popen.return_value.pid = 1
            started = lane.start(kind, REPO, 1, self.cfg, checkout=str(self.primary), tier="light")
        call = processes.Popen.call_args
        subprocess.run(call.args[0], cwd=call.kwargs["cwd"], env=call.kwargs["env"], check=True)
        meta = next(m for m in lane.status(self.cfg) if m["id"] == started["lane"])
        return call, meta

    def test_lane_runs_in_its_own_worktree_which_is_removed_at_the_end(self):
        call, meta = self.run_lane("dev", """printf '{"result":"%s"}' "$PWD"\n""")
        self.assertTrue(Path(meta["result"]).is_relative_to(worktree.root(self.cfg)))
        self.assertEqual(meta["result"], str(call.kwargs["cwd"]))
        self.assertFalse(Path(meta["result"]).exists())

    def test_lane_does_not_run_the_pmloop_package_of_its_worktree(self):
        (self.primary / "pmloop").mkdir()
        (self.primary / "pmloop" / "__init__.py").write_text("raise SystemExit('wrong pmloop')\n")
        git(self.primary, "add", ".")
        git(self.primary, "commit", "-q", "-m", "package")
        git(self.primary, "push", "-q", "origin", "main")
        _, meta = self.run_lane("dev", "echo '{\"result\":\"ok\"}'\n")
        self.assertEqual(meta["status"], "done")

    def test_unpushed_commit_is_kept_although_the_lane_reported_success(self):
        call, meta = self.run_lane("dev", "echo x > n; git add n; git commit -qm n; echo '{\"result\":\"all pushed\"}'\n")
        self.assertTrue((Path(call.kwargs["cwd"]) / "n").exists())
        self.assertIn("unpushed", meta["worktree_kept"])
        events = (self.tmp / "state" / "queue.jsonl").read_text()
        self.assertIn(str(call.kwargs["cwd"]), events)

    def test_reviewer_still_runs_in_the_given_checkout(self):
        with mock.patch("pmloop.brief.reviewer", return_value="review"):
            call, meta = self.run_lane("reviewer", """printf '{"result":"%s"}' "$PWD"\n""")
        self.assertEqual(meta["result"], str(self.primary))

    def test_guard_uses_the_worktree_from_the_environment(self):
        tree = self.tree()
        kw = {"env": {"PM_LOOP_AGENT_TYPE": "dev-lane", "PM_LOOP_LANE_WORKTREE": str(tree)}, "agent": None, "agent_type": None, "cwd": tree}
        self.assertFalse(self.bash_denied("git switch -c dev/1-x", **kw))
        self.assertFalse(self.denied("Edit", {"file_path": str(tree / "shared.txt")}, **kw))
        self.assertTrue(self.denied("Edit", {"file_path": str(self.primary / "shared.txt")}, **kw))
        self.assertTrue(self.bash_denied(f"cd {self.primary} && git switch main", **kw))


class GuardTest(LaneRepoCase):
    def setUp(self):
        super().setUp()
        self.mine, self.other = self.tree(4), self.tree(40)
        self.assertFalse(self.bash_denied(f"cd {self.mine} && git status"))

    def test_edit_outside_denied_and_inside_allowed(self):
        link = self.mine / "link"
        link.symlink_to(self.primary)
        for tool, key in (("Edit", "file_path"), ("Write", "file_path"), ("NotebookEdit", "notebook_path")):
            for path in (self.primary / "shared.txt", self.other / "shared.txt", self.mine / ".." / self.other.name / "x", link / "shared.txt",
                         Path(f"{self.mine}x/file"), Path("shared.txt")):
                with self.subTest(tool=tool, path=path):
                    self.assertTrue(self.denied(tool, {key: str(path)}))
            for path in (self.mine / "shared.txt", self.mine / "new" / "file", worktree.scratch(self.mine) / "body.txt"):
                with self.subTest(tool=tool, path=path):
                    self.assertFalse(self.denied(tool, {key: str(path)}))

    def test_git_outside_denied(self):
        p, o, m = self.primary, self.other, self.mine
        for command in (
            "git checkout main", "git switch main", "npm run format", f'cd {m} "" && git switch main', f"cd {m} || git switch main", f"git -C {m} status; git switch main",
            f"cd {m}/missing; git switch main", f"cd {m} | git switch main", f"true && cd {m}; git switch main",
            f"cd {p} && git checkout -b x",
            f"cd {m} && git -C {p} checkout main", f"cd {m} && git -C {o} switch -c x", f"cd {m} && git -C {p} reset --hard",
            f"cd {m} && cd {p} && ls", f"cd {m} && cd ../{o.name} && git switch main", f"cd {m} && (cd {p} && git switch main)",
            f"cd {m} && pushd {p}", f"cd {m} && P={p}; cd $P && git checkout main", f"cd {m} && cd - && git checkout main",
            f"cd {m} && git --git-dir={p}/.git checkout main", f"cd {m} && git --work-tree {p} checkout main",
            f"cd {m} && GIT_WORK_TREE={p} git checkout -- .", f"cd {m} && git -c core.worktree={p} checkout main",
            f"cd {m} && bash -c 'cd {p} && git checkout main'", f'cd {m} && echo "$(git -C {p} checkout main)"',
            f"cd {m} && echo `git -C {p} checkout main`", f"cd {m} && timeout 5 git -C {p} checkout main",
            f"cd {m} && bash <<'X'\ncd {p}\ngit checkout main\nX", f"cd {m} && git -C '{p} checkout main",
            f"cd {m} && cd $X && gh pr checkout 5",
        ):
            with self.subTest(command=command):
                self.assertTrue(self.bash_denied(command))

    def test_git_that_reaches_other_lanes_from_inside_denied(self):
        for command in ("git switch --ignore-other-worktrees main", "git checkout --ignore-other-worktrees main",
                        f"git worktree remove --force {self.other}", "git worktree add ../x", "git stash", "git stash pop"):
            with self.subTest(command=command):
                self.assertTrue(self.bash_denied(f"cd {self.mine} && {command}"))

    def test_git_inside_and_reads_allowed(self):
        m, s = self.mine, worktree.scratch(self.mine)
        for command in (
            "git checkout -b dev/4-x", "git switch -c dev/4-x", "git checkout -- shared.txt", "git switch --detach origin/main",
            "cd sub && git checkout -- file.txt", "cd sub && cd .. && git switch main", "(cd sub && ls); git switch -c x",
            f"git -C {m} switch -c x", "git -C sub checkout -- file.txt", f"git -C {self.primary} log -1", "git stash list", "git worktree list",
            'git commit -m "git -C /elsewhere checkout main"', f'git commit -m "cd {self.primary} && git checkout main"',
            f"git commit -F - <<'X'\nit's about cd {self.primary}\nX", 'eval "$(pm git-env dev)" && git push -u origin HEAD',
            f"cat {self.primary}/shared.txt", f"mkdir -p {s}/t && cd {s}/t && git init && git checkout -b y",
            f"git commit -m \"$(cat <<'X'\nit's not cd {self.primary}\nX\n)\"", f"cat > {s}/run.sh <<'X'\n# it's\ncd \"$(dirname \"$0\")\"\nX",
            "git rev-parse --git-dir", "gh pr checkout 5", "python3 - <<'X'\nprint(\"it's\")\nX",
        ):
            with self.subTest(command=command):
                self.assertFalse(self.bash_denied(f"cd {m} && {command}"))
        self.assertFalse(self.bash_denied("git switch -c dev/4-x", cwd=m))

    def test_a_worktree_belongs_to_the_first_lane_that_enters_it(self):
        self.assertTrue(self.bash_denied(f"cd {self.mine} && ls", agent="a2"))
        self.assertTrue(self.denied("Edit", {"file_path": str(self.mine / "shared.txt")}, agent="a2"))
        self.assertFalse(self.denied("Edit", {"file_path": str(self.other / "shared.txt")}, agent="a2"))
        self.assertTrue(self.bash_denied(f"cd {self.other} && ls"))

    def test_lane_without_a_worktree_is_refused(self):
        self.assertTrue(self.bash_denied("git switch main", agent="a3"))
        self.assertTrue(self.denied("Write", {"file_path": str(self.primary / "x")}, agent="a3"))

    def test_only_dev_lanes_are_confined(self):
        for agent_type in ("pm-loop:reviewer-light", "pm-loop:spike", "general-purpose", ""):
            with self.subTest(agent_type=agent_type):
                self.assertEqual(self.hook("Edit", {"file_path": str(self.primary / "x")}, agent_type=agent_type), {})
                self.assertEqual(self.hook("Bash", {"command": "git switch main"}, agent_type=agent_type), {})

    def test_rule_can_be_turned_off(self):
        (self.primary / ".pm-loop.toml").write_text("[lanes]\ndeny_outside_worktree = false\n")
        self.assertFalse(self.bash_denied("git switch main"))

    def test_hook_runs_for_the_edit_tools(self):
        hooks = json.loads((REPO_ROOT / "hooks" / "hooks.json").read_text())["hooks"]
        matcher = next(h["matcher"] for h in hooks["PreToolUse"] if "lane-guard" in h["hooks"][0]["command"])
        self.assertLessEqual({"Agent", "Bash", "Edit", "Write", "NotebookEdit"}, set(matcher.split("|")))


class FinishTest(LaneRepoCase):
    def setUp(self):
        super().setUp()
        self.wt = self.tree()

    def assertKept(self, reason):
        kept = worktree.finish(self.wt)
        self.assertIn(reason, kept or "removed")
        self.assertTrue(self.wt.exists())

    def assertRemoved(self):
        self.assertIsNone(worktree.finish(self.wt))
        self.assertFalse(self.wt.exists())
        self.assertFalse(worktree.scratch(self.wt).exists())

    def test_clean_worktree_removed(self):
        self.assertRemoved()

    def test_pushed_work_removed_with_ignored_files_and_scratch(self):
        git(self.wt, "switch", "-q", "-c", "dev/1-x")
        self.commit(self.wt)
        git(self.wt, "push", "-q", "-u", "origin", "HEAD")
        (self.wt / "build").mkdir()
        (self.wt / "build" / "out").write_text("x")
        (worktree.scratch(self.wt) / "body").write_text("x")
        self.assertRemoved()

    def test_amended_then_pushed_branch_removed(self):
        git(self.wt, "switch", "-q", "-c", "dev/1-x")
        self.commit(self.wt)
        git(self.wt, "commit", "-q", "--amend", "-m", "better")
        git(self.wt, "push", "-q", "origin", "HEAD")
        self.assertRemoved()

    def test_rebased_then_pushed_branch_removed(self):
        git(self.wt, "switch", "-q", "-c", "dev/1-x")
        self.commit(self.wt)
        self.commit(self.primary, "base.txt")
        git(self.primary, "push", "-q", "origin", "main")
        git(self.wt, "fetch", "-q", "origin")
        git(self.wt, "rebase", "-q", "origin/main")
        git(self.wt, "push", "-q", "origin", "HEAD")
        self.assertRemoved()

    def test_commit_reset_away_on_a_branch_kept_and_named(self):
        for number, undo in enumerate((("reset", "-q", "--hard", "HEAD~1"), ("reset", "-q", "--hard", "origin/main"), ("switch", "-q", "-C", "dev/2-x", "origin/main"))):
            with self.subTest(undo=undo):
                self.wt = self.tree(2)
                git(self.wt, "switch", "-q", "-C", f"dev/{number}-y" if undo[0] == "reset" else "dev/2-x")
                self.commit(self.wt, f"lost{number}.txt")
                lost = git(self.wt, "rev-parse", "--short", "HEAD")
                git(self.wt, *undo)
                self.assertKept(lost)

    def test_commit_reset_away_before_an_amend_kept(self):
        git(self.wt, "switch", "-q", "-c", "dev/1-x")
        self.commit(self.wt, "lost.txt")
        lost = git(self.wt, "rev-parse", "--short", "HEAD")
        git(self.wt, "reset", "-q", "--hard", "HEAD~1")
        self.commit(self.wt, "good.txt")
        git(self.wt, "commit", "-q", "--amend", "-m", "better")
        git(self.wt, "push", "-q", "origin", "HEAD")
        self.assertKept(lost)

    def test_any_commit_subject_leaves_this_lane_and_the_next_one_removable(self):
        subjects = ("a \u2028 b", "a \u2029 b", "a \x85 b", "a \x0c b", "a \r b", "a \t b")
        for number, subject in enumerate([*(s.encode() for s in subjects), b"not utf-8 \xff\xfe"]):
            with self.subTest(subject=subject):
                first, second = self.tree(1), self.tree(2)
                git(first, "switch", "-q", "-c", f"dev/1-{number}")
                message = self.tmp / "message"
                message.write_bytes(subject)
                for amend in ((), ("--amend",)):
                    (first / "new.txt").write_text(f"{number} {amend}")
                    git(first, "add", ".")
                    git(first, "commit", "-q", *amend, "-F", str(message))
                git(first, "push", "-q", "origin", "HEAD")
                self.assertIsNone(worktree.finish(first))
                self.assertIsNone(worktree.finish(second))

    def test_activity_of_a_parallel_lane_does_not_keep_pushed_work(self):
        for rewrite in (("commit", "-q", "--amend", "-m", "better"), ("rebase", "-q", "origin/main")):
            with self.subTest(rewrite=rewrite):
                self.wt, other = self.tree(1), self.tree(2)
                with self.at("09:00"):
                    git(self.wt, "switch", "-q", "-c", f"dev/1-{rewrite[0]}")
                with self.at("10:00"):
                    self.commit(self.wt)
                self.commit(self.primary, f"base-{rewrite[0]}.txt")
                git(self.primary, "push", "-q", "origin", "main")
                git(self.wt, "fetch", "-q", "origin")
                with self.at("10:30"):
                    git(other, "switch", "-q", "-c", f"dev/2-{rewrite[0]}")
                with self.at("11:00"):
                    self.commit(other, "other.txt")
                with self.at("12:00"):
                    git(self.wt, *rewrite)
                git(self.wt, "push", "-q", "origin", "HEAD")
                self.assertRemoved()

    def test_commit_that_a_rebase_kept_and_a_reset_dropped_is_named(self):
        for number, branch_first in enumerate((True, False)):
            with self.subTest(branch_first=branch_first):
                self.wt = self.tree(1)
                switch = ("switch", "-q", "-c", f"dev/1-{number}")
                if branch_first:
                    git(self.wt, *switch)
                for name in ("a", "b", "c"):
                    self.commit(self.wt, f"{name}{number}.txt")
                kept, dropped = (git(self.wt, "rev-parse", "--short=12", rev) for rev in ("HEAD~1", "HEAD"))
                if not branch_first:
                    git(self.wt, *switch)
                with mock.patch.dict(os.environ, {"GIT_SEQUENCE_EDITOR": "sed -i '$!{/^pick.*c[0-9].txt/d}'"}):
                    git(self.wt, "rebase", "-q", "-i", "origin/main")
                self.assertEqual(git(self.wt, "rev-parse", "--short=12", "HEAD"), kept)
                git(self.wt, "reset", "-q", "--hard", "origin/main")
                self.assertKept(kept)
                self.assertNotIn(dropped, worktree.finish(self.wt))

    def test_modified_staged_and_untracked_files_kept(self):
        (self.wt / "shared.txt").write_text("two\n")
        self.assertKept("uncommitted")
        git(self.wt, "add", ".")
        self.assertKept("uncommitted")
        git(self.wt, "checkout", "-q", "HEAD", "--", ".")
        git(self.wt, "config", "status.showUntrackedFiles", "no")
        (self.wt / "untracked").write_text("x")
        self.assertKept("uncommitted")

    def test_unpushed_branch_kept_even_after_switching_away(self):
        git(self.wt, "switch", "-q", "-c", "dev/1-x")
        self.commit(self.wt)
        self.assertKept("unpushed")
        git(self.wt, "switch", "-q", "--detach", "origin/main")
        self.assertKept("unpushed")

    def test_unpushed_detached_commit_kept_even_after_switching_away(self):
        self.commit(self.wt)
        self.assertKept("unpushed")
        git(self.wt, "switch", "-q", "--detach", "origin/main")
        self.assertKept("unpushed")

    def test_unpushed_work_on_a_deleted_branch_kept(self):
        git(self.wt, "switch", "-q", "-c", "dev/1-x")
        self.commit(self.wt)
        git(self.wt, "switch", "-q", "--detach", "origin/main")
        git(self.wt, "branch", "-q", "-D", "dev/1-x")
        self.assertKept("unpushed")

    def test_unfinished_rebase_kept(self):
        self.commit(self.primary)
        git(self.primary, "push", "-q", "origin", "main")
        git(self.wt, "fetch", "-q", "origin")
        git(self.wt, "switch", "-q", "--detach", "origin/main")
        with mock.patch.dict(os.environ, {"GIT_SEQUENCE_EDITOR": "sed -i s/^pick/edit/"}):
            git(self.wt, "rebase", "-q", "-i", "HEAD~1")
        self.assertKept("unfinished")

    def test_git_error_kept(self):
        (self.wt / ".git").write_text("gitdir: /nonexistent\n")
        self.assertKept("git")

    def test_subagent_stop_removes_only_the_worktree_of_that_lane(self):
        other = self.tree(2)
        self.assertFalse(self.bash_denied(f"cd {self.wt} && ls", agent="a1"))
        self.assertFalse(self.bash_denied(f"cd {other} && ls", agent="a2"))
        self.assertEqual(self.hook(None, {}, script="lane-end.py", agent="a1"), {})
        self.assertFalse(self.wt.exists())
        (other / "untracked").write_text("x")
        said = self.hook(None, {}, script="lane-end.py", agent="a2")
        self.assertIn(str(other), said["systemMessage"])
        self.assertTrue(other.exists())
        self.assertFalse(self.bash_denied(f"cd {other} && ls", agent="a2"))

    def test_lane_end_hook_is_registered(self):
        self.assertIn("lane-end.py", (REPO_ROOT / "hooks" / "hooks.json").read_text())


if __name__ == "__main__":
    unittest.main()
