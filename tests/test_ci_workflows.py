"""Which events start the CI workflows, and what their caches may write."""

from pathlib import Path
import unittest

import yaml

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github/workflows"


def events(name):
    # YAML 1.1 reads the key `on` as true.
    return yaml.safe_load((WORKFLOWS / name).read_text())[True]


class WorkflowEventTests(unittest.TestCase):
    def test_validate_runs_once_per_pull_request_commit_but_not_on_drafts(self):
        # grumpyLab-config-private#365: a draft is skipped; marking it ready starts the run.
        self.assertEqual(events("validate.yml"), {
            "push": {"branches": ["main"]},
            "pull_request": {"types": ["opened", "synchronize", "reopened", "ready_for_review"]}})
        job = yaml.safe_load((WORKFLOWS / "validate.yml").read_text())["jobs"]["check"]
        self.assertEqual(job["if"], "github.event_name != 'pull_request' || !github.event.pull_request.draft")

    def test_secret_scan_runs_on_every_push_and_pull_request(self):
        # docs/specifications/access-specification.md, "Leakage prevention": drafts included.
        workflow = yaml.safe_load((WORKFLOWS / "secret-scan.yml").read_text())
        self.assertEqual(workflow[True], {"push": None, "pull_request": None})
        self.assertNotIn("if", workflow["jobs"]["gitleaks"])

    def test_a_newer_push_cancels_a_running_scan_except_on_main(self):
        concurrency = yaml.safe_load((WORKFLOWS / "secret-scan.yml").read_text())["concurrency"]
        self.assertIn("github.ref", concurrency["group"])
        self.assertIn("github.event_name", concurrency["group"])
        self.assertEqual(concurrency["cancel-in-progress"], "${{ github.ref != 'refs/heads/main' }}")


class IdentityCheckTests(unittest.TestCase):
    """docs/specifications/ai-pdlc-specification.md#identity."""

    def test_every_pull_request_is_checked_without_its_texts_in_the_shell(self):
        steps = yaml.safe_load((WORKFLOWS / "validate.yml").read_text())["jobs"]["check"]["steps"]
        [step] = [step for step in steps if "commit_identity.py" in step.get("run", "")]
        self.assertEqual(step["if"], "github.event_name == 'pull_request'")
        self.assertNotIn("${{", step["run"])
        self.assertEqual(step["env"]["BRANCH"], "${{ github.head_ref }}")


class ToolboxImageCacheTests(unittest.TestCase):
    """A pull request must not write the toolbox image that main uses."""

    def steps(self):
        return yaml.safe_load((WORKFLOWS / "validate.yml").read_text())["jobs"]["check"]["steps"]

    def test_only_a_push_to_main_saves_the_image(self):
        saves = [step for step in self.steps() if step.get("uses", "").startswith("actions/cache/save@")]
        self.assertTrue(saves)
        for step in saves:
            self.assertIn("github.event_name == 'push'", step.get("if", ""))

    def test_the_image_is_restored_only_on_its_exact_key(self):
        for step in self.steps():
            if step.get("uses", "").startswith(("actions/cache@", "actions/cache/restore@")):
                self.assertNotIn("restore-keys", step.get("with", {}))


if __name__ == "__main__":
    unittest.main()
