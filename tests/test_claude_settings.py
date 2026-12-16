import fnmatch
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
SETTINGS = json.loads((ROOT / ".claude" / "settings.json").read_text())
SCRIPT = ROOT / os.environ.get("AGENT_GUARD_SCRIPT", "scripts/agent-guard")
loader = importlib.machinery.SourceFileLoader(
    "agent_guard", str(SCRIPT)
)
spec = importlib.util.spec_from_loader("agent_guard", loader)
agent_guard = importlib.util.module_from_spec(spec)
loader.exec_module(agent_guard)

EXPECTED_DENY_RULES = {
    *(f"Bash({prefix}{command})" for prefix in ("", "scripts/toolbox ") for command in (
        "make tf-apply-private*", "make dns-apply*", "make dns-force*", "make bws-push*",
        "make sandbox-host-apply*", "make ldap-ids-apply*",
        "terraform apply*", "terraform -chdir=* apply*", "terraform destroy*",
        "terraform -chdir=* destroy*", "terraform import*", "terraform state *",
        "octodns apply*", "octodns force*", "octodns-sync *--doit*",
        "scripts/push-secrets-manager.py*", "python3 scripts/push-secrets-manager.py*",
        "bws secret create*", "bws secret edit*", "bws secret delete*",
        "scripts/sandbox-host-tf apply*", "python3 scripts/sandbox-host-tf apply*",
    )),
    "Bash(scripts/private-tf apply*)",
    "Bash(./scripts/private-tf apply*)",
    "Bash(python3 scripts/private-tf apply*)",
    "Bash(scripts/toolbox python3 scripts/private-tf apply*)",
}
# A second layer behind agent-guard; these rules rarely match text.
KEPT_ASK_RULES = {
    "Bash(ssh *)",
    "Bash(scp *)",
    "Bash(*make podman-*)",
    "Bash(*make ansible-ping-private*)",
    "Bash(*make tf-init-private*)",
    "Bash(*make template-promote*)",
    "Bash(*make template-rollback*)",
}
# Removed ask rule: a command it protected, which agent-guard must now ask about or refuse.
RULES_MOVED_TO_GUARD = {
    "Bash(ansible-playbook *)": "ansible-playbook -i hosts.yml site.yml",
    "Bash(*toolbox ansible-playbook *)": "scripts/toolbox ansible-playbook -i hosts.yml site.yml",
    "Bash(ansible *)": "ansible all -m ping",
    "Bash(*toolbox ansible *)": "scripts/toolbox ansible all -m ping",
    "Bash(*toolbox ssh *)": "scripts/toolbox ssh web01.example.com",
    "Bash(*toolbox scp *)": "scripts/toolbox scp f web01.example.com:/tmp/",
    "Bash(*CMD=*ansible*)": "make tb CMD='ansible all -m ping'",
    "Bash(*make vm-converge*)": "scripts/toolbox make vm-converge",
    "Bash(*make agent-host-converge*)": "scripts/toolbox make agent-host-converge",
    "Bash(*agent-access*)": "scripts/toolbox make agent-access-sudo-grant",
    "Bash(*seed-agent-root-key*)": "scripts/seed-agent-root-key.sh",
    "Bash(*bootstrap-agent-jump-host*)": "sudo scripts/bootstrap-agent-jump-host.sh",
    "Bash(*make tf-plan-private*)": "scripts/toolbox make tf-plan-private",
    "Bash(*make dns-plan*)": "scripts/toolbox make dns-plan",
    "Bash(*make bootstrap-recreate*)": "make bootstrap-recreate",
    "Bash(*proxmox-access-bootstrap*)": "scripts/toolbox make proxmox-access-bootstrap",
    "Bash(git push *)": "git push origin main",
}
REMOVED_RULES = {
    "Bash(*tf-apply-private*)",
    "Bash(*terraform * apply*)",
    "Bash(*private-tf*apply*)",
    "Bash(*terraform * destroy*)",
    "Bash(*dns-apply*)",
    "Bash(*dns-force*)",
    "Bash(*bws-push*)",
    "Bash(*push-secrets-manager*)",
    "Bash(*sandbox-host-apply*)",
    "Bash(*ansible-playbook *)",
    "Bash(*ansible *)",
    "Bash(*ssh *)",
    "Bash(*scp *)",
}
FALSE_POSITIVE_COMMANDS = [
    'git commit -m "Fix the private-tf apply gate"',
    'echo "make tf-apply-private failed" >> notes.md',
    'grep -n "terraform apply" docs/x.md',
    'gh pr create --title "terraform apply docs"',
]
PROTECTED_PATH_RULES = {
    "Read(./.env)",
    "Edit(./.env)",
    "Read(./secrets/runtime/**)",
    "Read(./**/terraform.tfvars)",
    "Read(./.env.*)",
    "Edit(./.env.*)",
    "Read(./**/terraform.tfvars.json)",
    "Read(./**/*.auto.tfvars)",
    "Read(./**/*.auto.tfvars.json)",
    "Read(./**/*.tfstate)",
    "Read(./**/*.tfstate.*)",
    "Read(./**/*.tfplan)",
}


def _bash_patterns(entries):
    return [
        entry[len("Bash(") : -1]
        for entry in entries
        if entry.startswith("Bash(") and entry.endswith(")")
    ]


class ClaudeSettingsTests(unittest.TestCase):
    def test_tier3_make_targets_have_deny_backstops(self):
        deny_patterns = _bash_patterns(SETTINGS["permissions"]["deny"])
        for target in agent_guard.MAKE_TIER3_TARGETS:
            with self.subTest(target=target):
                command = f"make {target}"
                self.assertTrue(
                    any(fnmatch.fnmatchcase(command, pattern) for pattern in deny_patterns),
                    f"No deny backstop matches {command!r}",
                )

    def test_permission_rules_are_narrowed(self):
        permissions = SETTINGS["permissions"]
        deny_rules = set(permissions["deny"])
        ask_rules = set(permissions["ask"])
        self.assertTrue(EXPECTED_DENY_RULES.issubset(deny_rules))
        self.assertTrue(KEPT_ASK_RULES.issubset(ask_rules))
        self.assertTrue(REMOVED_RULES.isdisjoint(deny_rules | ask_rules))

    def test_guard_covers_the_removed_ask_rules(self):
        self.assertTrue(set(RULES_MOVED_TO_GUARD).isdisjoint(SETTINGS["permissions"]["ask"]))
        for rule, command in RULES_MOVED_TO_GUARD.items():
            with self.subTest(rule=rule):
                self.assertIsNotNone(agent_guard.decide(command))

    def test_sandbox_converges_never_ask(self):
        """A playbook's name must not match an ask rule, as `*agent-access*` once did."""
        ask_patterns = _bash_patterns(SETTINGS["permissions"]["ask"])
        playbooks = sorted(path.name for path in (ROOT / "orchestration/ansible/playbooks").glob("*.yml"))
        self.assertTrue(playbooks)
        commands = ["scripts/toolbox make sandbox-converge SANDBOX_ARGS='sbx-agentacc converge-base.yml --tags agent_accounts --check'"]
        commands += [f"{prefix}make sandbox-converge SANDBOX_ARGS='sbx-demo {playbook} --check'"
                     for prefix in ("", "scripts/toolbox ") for playbook in playbooks]
        for command in commands:
            with self.subTest(command=command):
                self.assertIsNone(agent_guard.decide(command))
                self.assertEqual([p for p in ask_patterns if fnmatch.fnmatchcase(command, p)], [])

    def test_protected_path_read_and_edit_rules_remain(self):
        deny_rules = set(SETTINGS["permissions"]["deny"])
        self.assertTrue(PROTECTED_PATH_RULES.issubset(deny_rules))

    def test_the_example_env_file_is_carved_out_after_the_env_files_are_denied(self):
        # A "!" rule carves only out of ./path rules listed before it in the same list.
        deny = SETTINGS["permissions"]["deny"]
        for tool in ("Read", "Edit"):
            with self.subTest(tool=tool):
                self.assertLess(deny.index(f"{tool}(./.env.*)"), deny.index(f"{tool}(!.env.example)"))

    def test_allow_rules_do_not_match_tier3_commands(self):
        allow_patterns = _bash_patterns(SETTINGS["permissions"]["allow"])
        commands = [
            "terraform apply",
            "terraform destroy",
            "scripts/private-tf apply",
            *(f"make {target}" for target in agent_guard.MAKE_TIER3_TARGETS),
        ]
        for command in commands:
            with self.subTest(command=command):
                self.assertFalse(
                    any(fnmatch.fnmatchcase(command, pattern) for pattern in allow_patterns),
                    f"An allow rule matches {command!r}",
                )

    def test_narrowed_deny_rules_do_not_match_commit_or_grep_text(self):
        deny_patterns = _bash_patterns(SETTINGS["permissions"]["deny"])
        for command in FALSE_POSITIVE_COMMANDS:
            for pattern in deny_patterns:
                with self.subTest(command=command, pattern=pattern):
                    self.assertFalse(
                        fnmatch.fnmatchcase(command, pattern),
                        f"{pattern!r} matches non-execution command {command!r}",
                    )

    def test_pre_tool_use_hook_invokes_agent_guard(self):
        hooks = SETTINGS["hooks"]["PreToolUse"]
        self.assertTrue(
            any(
                "scripts/agent-guard" in hook.get("command", "")
                for entry in hooks
                for hook in entry.get("hooks", [])
            )
        )


if __name__ == "__main__":
    unittest.main()
