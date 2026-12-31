"""Which events start the CI workflows, and what their caches may write."""

from pathlib import Path
import unittest

import yaml

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github/workflows"


def events(name):
    # YAML 1.1 reads the key `on` as true.
    return yaml.safe_load((WORKFLOWS / name).read_text())[True]


def validate_job(jobs=None):
    """The job of validate.yml that does the work: `part`, on four machines, or `check` alone before the workflow was divided."""
    jobs = jobs or yaml.safe_load((WORKFLOWS / "validate.yml").read_text())["jobs"]
    return jobs.get("part", jobs["check"])


class WorkflowEventTests(unittest.TestCase):
    def test_validate_runs_once_per_pull_request_commit_but_not_on_drafts(self):
        # grumpyLab-config-private#365: a draft is skipped; marking it ready starts the run.
        self.assertEqual(events("validate.yml"), {
            "push": {"branches": ["main"]},
            "pull_request": {"types": ["opened", "synchronize", "reopened", "ready_for_review"]}})
        self.assertEqual(validate_job()["if"], "github.event_name != 'pull_request' || !github.event.pull_request.draft")

    def test_the_check_that_a_merge_requires_needs_every_part(self):
        jobs = yaml.safe_load((WORKFLOWS / "validate.yml").read_text())["jobs"]
        if "part" not in jobs:
            self.skipTest("the workflow isn't divided yet")
        runs = [one["run"] for one in jobs["part"]["strategy"]["matrix"]["include"]]
        self.assertEqual(runs, [f"check CHECK_PARTS=test TEST_PART={number}/3" for number in (1, 2, 3)] + ["check-without-tests"])
        self.assertEqual(jobs["check"]["needs"], "part")
        self.assertTrue(jobs["check"]["if"].startswith("always() && "))  # a job that is left out counts as passed
        self.assertIn('"$RESULT" == success', jobs["check"]["steps"][0]["run"])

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
        [step] = [step for step in validate_job()["steps"] if "commit_identity.py" in step.get("run", "")]
        self.assertEqual(step["if"].removeprefix("matrix.others && "), "github.event_name == 'pull_request'")
        self.assertNotIn("${{", step["run"])
        self.assertEqual(step["env"]["BRANCH"], "${{ github.head_ref }}")


class ToolboxImageCacheTests(unittest.TestCase):
    """A pull request must not write the toolbox image that main uses."""

    def steps(self):
        return validate_job()["steps"]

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
