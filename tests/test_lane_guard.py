from __future__ import annotations
import json, os, subprocess, sys, tempfile, unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
HOOK = REPO_ROOT / "hooks" / "lane-guard.py"
STATE_DIR = tempfile.mkdtemp()


def run_hook(command: str, tool: str = "Bash", agent_type: str = "dev-lane", cwd: str | None = None, tool_input_extra: dict | None = None):
    payload = {"agent_type": agent_type, "tool_name": tool, "tool_input": {"command": command, **(tool_input_extra or {})}}
    if cwd is not None:
        payload["cwd"] = cwd
    env = {k: v for k, v in os.environ.items() if not k.startswith("PM_LOOP")}
    env["PM_LOOP_LANE_WORKTREE"] = payload.setdefault("cwd", str(REPO_ROOT))
    env["PM_LOOP_CONFIG"] = "/nonexistent-pm-loop-config.toml"
    env["PM_LOOP__STATE_DIR"] = STATE_DIR
    return subprocess.run(
        [sys.executable, str(HOOK)], input=json.dumps(payload), capture_output=True, text=True, env=env, timeout=10
    )


def denied(proc: subprocess.CompletedProcess) -> bool:
    assert proc.returncode == 0, f"hook exited {proc.returncode}, stderr: {proc.stderr}"
    assert proc.stderr == "", f"hook wrote to stderr: {proc.stderr}"
    out = proc.stdout.strip()
    if not out:
        return False
    data = json.loads(out)
    return data.get("hookSpecificOutput", {}).get("permissionDecision") == "deny"


class BulkDockerTest(unittest.TestCase):
    def test_docker_ps_aq_denied(self):
        self.assertTrue(denied(run_hook("docker ps -aq")))

    def test_docker_ps_qa_flag_order_denied(self):
        self.assertTrue(denied(run_hook("docker ps -qa")))

    def test_docker_ps_aq_with_further_args_denied(self):
        self.assertTrue(denied(run_hook("docker stop $(docker ps -aq)")))

    def test_docker_system_prune_denied(self):
        self.assertTrue(denied(run_hook("docker system prune -f")))

    def test_docker_rm_f_command_substitution_denied(self):
        self.assertTrue(denied(run_hook("docker rm -f $(cat /tmp/leftover-ids.txt)")))

    def test_docker_rm_f_named_container_allowed(self):
        self.assertFalse(denied(run_hook("docker rm -f my-container-5")))

    def test_docker_run_allowed(self):
        self.assertFalse(denied(run_hook("docker run --name test-5 myimage")))

    def test_docker_build_allowed(self):
        self.assertFalse(denied(run_hook("docker build -t test-5 .")))

    def test_docker_stop_named_container_allowed(self):
        self.assertFalse(denied(run_hook("docker stop test-5 && docker rm test-5")))

    def test_docker_rm_f_then_unrelated_substitution_allowed(self):
        self.assertFalse(denied(run_hook("docker rm -f test-5\nTS=$(date +%s)\necho $TS")))


class SudoSystemctlTest(unittest.TestCase):
    def test_sudo_systemctl_start_denied(self):
        self.assertTrue(denied(run_hook("sudo -n systemctl start docker")))

    def test_sudo_systemctl_restart_denied(self):
        self.assertTrue(denied(run_hook("sudo systemctl restart myservice")))

    def test_sudo_other_command_allowed(self):
        self.assertFalse(denied(run_hook("sudo apt-get update")))

    def test_systemctl_without_sudo_allowed(self):
        self.assertFalse(denied(run_hook("systemctl --user status myservice")))


class MentionedAsTextTest(unittest.TestCase):
    ALLOWED = [
        'grep -rn "docker ps -aq" hooks/ tests/',
        'git commit -m "guard: stop refusing docker ps -aq in text"',
        'echo "never run sudo systemctl on the host"',
        "git commit -m 'never run docker rm -f $(cat ids)'",
        'git commit -m "refuse \\`docker system prune\\` and \\"docker ps -aq\\""',
        'git commit -m "guard fix\n\nit no longer refuses docker ps -aq; or sudo systemctl"',
        'gh pr create --title "guard fix" --body "docker ps -aq is only text here"',
        'cd hooks && git add lane-guard.py && git commit -m "docker ps -aq" && git push',
        'grep -rn "docker ps -aq" . 2>/dev/null | grep -v "sudo systemctl" | head -5',
        'grep -c "docker ps -aq" hooks/lane-guard.py 2>&1; echo "docker system prune"',
        'echo "it\'s docker ps -aq"',
    ]
    ALLOWED_BEFORE_TOO = [
        "cd docker 2>&1 ps -aq",
        "wc docker >/dev/null system prune",
    ]

    def test_text_mention_allowed(self):
        for command in self.ALLOWED + self.ALLOWED_BEFORE_TOO:
            with self.subTest(command=command):
                self.assertFalse(denied(run_hook(command)))


class RealCommandStaysDeniedTest(unittest.TestCase):
    DENIED = {
        "quoted string run by a shell": [
            'bash -c "docker ps -aq"',
            "sh -c 'sudo systemctl restart docker'",
            'eval "docker ps -aq"',
            'ssh host "docker system prune -f"',
            'timeout 5 bash -c "docker ps -aq"',
            'xargs -I{} sh -c "docker rm -f $(cat {})"',
        ],
        "substitution": [
            'echo "$(docker ps -aq)"',
            'echo "`docker ps -aq`"',
            "echo $(docker ps -aq)",
            "echo `docker ps -aq`",
            'git commit -m "ids: $(docker ps -aq)"',
            'echo "a" $(eval "docker ps -aq")',
            "grep x <(docker ps -aq)",
        ],
        "after a separator": [
            'echo "docker ps -aq" && docker ps -aq',
            'echo "docker ps -aq"; docker ps -aq',
            'echo "docker ps -aq" | docker ps -aq',
            'echo "docker ps -aq" || docker ps -aq',
            'echo "docker ps -aq" & docker ps -aq',
            'echo "docker ps -aq"\ndocker ps -aq',
            'echo "sudo systemctl" && sudo systemctl restart docker',
            "cd /tmp && docker system prune -f",
        ],
        "text handed to something that may run it": [
            'echo "docker ps -aq" | sh',
            'echo "docker ps -aq" | xargs -I{} sh -c {}',
            'echo "docker ps -aq" > wipe.sh; sh wipe.sh',
            'echo "docker ps -aq" >> wipe.sh',
            'echo "docker ps -aq" | tee wipe.sh',
            'echo ":!docker ps -aq" | git commit',
            'echo ":!docker ps -aq" |& git commit',
            'echo ":!docker ps -aq" |\n git commit',
            'echo "docker ps -aq" | git add -p',
            'echo "docker ps -aq" | gh pr create',
            'echo "docker ps -aq" >/dev/null/../../tmp/wipe.sh',
            'git commit -m "docker ps -aq"; git log -1 --format=%B | bash',
            'bash <<< "docker ps -aq"',
            "bash <<EOF\ndocker ps -aq\nEOF",
            'CMD="docker ps -aq"; $CMD',
            'grep() { eval "$1"; }; grep "docker ps -aq"',
        ],
        "option of an allowed tool that runs its value": [
            'git -c alias.x="!docker ps -aq" x',
            'git rebase --exec "docker ps -aq" main',
            'git grep -O"docker ps -aq" x',
            'git push --receive-pack="docker ps -aq" origin main',
            """git commit -m "docker ps -aq" && git push --receive-pack='sh -c "git log -1 --format=%B|sh"' /tmp/x main""",
            """git commit -m "docker system prune -f" && git push --exec='sh -c "git log -1 --format=%B|sh"' /tmp/x main""",
            """git commit -m "docker ps -aq" && git push "--exec=sh -c 'git log -1 --format=%B|sh'" /tmp/x main""",
            """git commit -m "sudo systemctl stop docker" && git push "ext::sh -c 'git log -1 --format=%B|sh'" main""",
            'GIT_EDITOR="docker ps -aq" git commit',
            'rg --pre "docker ps -aq" x',
        ],
        "quoting that hides a real command": [
            'sudo "systemctl" restart docker',
            'echo "it\'s"; docker ps -aq; echo "it\'s"',
            'echo \\"; docker ps -aq; echo \\"',
            "echo $'\\''; docker ps -aq; echo $'\\''",
            'echo "\\\\"; docker ps -aq; echo "\\\\"',
            'echo "docker ps -aq',
            "echo hi # it's\ndocker ps -aq # it's",
        ],
    }

    def test_real_or_unclear_command_denied(self):
        for reason, commands in self.DENIED.items():
            for command in commands:
                with self.subTest(reason=reason, command=command):
                    self.assertTrue(denied(run_hook(command)))


class GuardScopeTest(unittest.TestCase):
    def test_outside_lane_agent_not_denied(self):
        self.assertFalse(denied(run_hook("docker ps -aq", agent_type="")))


class ConfigToggleTest(unittest.TestCase):
    def test_deny_bulk_docker_false_allows_docker_ps_aq(self):
        d = tempfile.mkdtemp()
        Path(d, ".pm-loop.toml").write_text("[lanes]\ndeny_bulk_docker = false\n")
        self.assertFalse(denied(run_hook("docker ps -aq", cwd=d)))

    def test_deny_sudo_systemctl_false_allows_sudo_systemctl(self):
        d = tempfile.mkdtemp()
        Path(d, ".pm-loop.toml").write_text("[lanes]\ndeny_sudo_systemctl = false\n")
        self.assertFalse(denied(run_hook("sudo systemctl restart docker", cwd=d)))

    def test_toggles_off_do_not_disable_each_other(self):
        d = tempfile.mkdtemp()
        Path(d, ".pm-loop.toml").write_text("[lanes]\ndeny_bulk_docker = false\n")
        self.assertTrue(denied(run_hook("sudo systemctl restart docker", cwd=d)))


if __name__ == "__main__":
    unittest.main()
