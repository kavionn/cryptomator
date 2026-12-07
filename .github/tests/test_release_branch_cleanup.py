import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

import yaml


WORKFLOW = Path(__file__).resolve().parents[1] / "workflows" / "build-release.yml"
RELEASE_REF = "refs/heads/codex/release-3.0.0"


class ReleaseBranchCleanupTest(unittest.TestCase):
    def setUp(self):
        work = Path(self.enterContext(TemporaryDirectory()))
        self.repo = work / "checkout"
        self.repo.mkdir()
        self.origin = work / "origin.git"
        self.git(self.repo, "init", "--initial-branch=develop")
        self.git(self.repo, "config", "user.name", "Release cleanup test")
        self.git(self.repo, "config", "user.email", "release-test@example.test")
        self.git(self.repo, "config", "commit.gpgsign", "false")
        self.git(self.repo, "commit", "--allow-empty", "-m", "Release commit")
        self.release_sha = self.git(self.repo, "rev-parse", "HEAD")
        self.git(self.repo, "branch", "codex/release-3.0.0")
        self.git(self.repo, "tag", "--no-sign", "-a", "3.0.0", "-m", "Release 3.0.0")
        self.git(work, "clone", "--bare", str(self.repo), str(self.origin))
        self.git(self.repo, "remote", "add", "origin", str(self.origin))

        workflow = yaml.load(WORKFLOW.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
        steps = workflow["jobs"]["build"]["steps"]
        self.command = next(step["run"] for step in steps if step["name"] == "Hapus cabang rilis sementara")

    @staticmethod
    def git(repo, *args):
        return subprocess.check_output(
            ["git", *args], cwd=repo, text=True, encoding="utf-8", stderr=subprocess.STDOUT,
        ).strip()

    def run_cleanup(self, *, ref=RELEASE_REF, tag="3.0.0", sha=None):
        return subprocess.run(
            ["bash", "--noprofile", "--norc", "-e", "-c", self.command],
            cwd=self.repo,
            env=os.environ | {"GITHUB_REF": ref, "GITHUB_SHA": sha or self.release_sha, "RELEASE_TAG": tag},
            capture_output=True, text=True, encoding="utf-8",
        )

    def branch_sha(self):
        return self.git(self.origin, "for-each-ref", "--format=%(objectname)", RELEASE_REF)

    def advance_checkout(self):
        self.git(self.repo, "commit", "--allow-empty", "-m", "New work")
        return self.git(self.repo, "rev-parse", "HEAD")

    def test_deletes_the_released_branch_and_keeps_its_annotated_tag(self):
        result = self.run_cleanup()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.branch_sha(), "")
        self.assertEqual(self.git(self.origin, "rev-parse", "refs/tags/3.0.0^{commit}"), self.release_sha)
        self.assertEqual(self.git(self.origin, "rev-parse", "refs/heads/develop"), self.release_sha)

        result = self.run_cleanup()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_skips_unrelated_branches_and_tag_names(self):
        for ref, tag in (("refs/heads/develop", "3.0.0"), (RELEASE_REF, "3.0.1"), (RELEASE_REF, "latest")):
            with self.subTest(ref=ref, tag=tag):
                result = self.run_cleanup(ref=ref, tag=tag)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(self.branch_sha(), self.release_sha)
                self.assertEqual(self.git(self.origin, "rev-parse", "refs/heads/develop"), self.release_sha)

    def test_refuses_to_delete_when_the_tag_is_missing_or_points_elsewhere(self):
        result = self.run_cleanup(sha=self.advance_checkout())
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("commit yang berbeda", result.stdout)
        self.assertEqual(self.branch_sha(), self.release_sha)

        self.git(self.origin, "update-ref", "-d", "refs/tags/3.0.0")
        result = self.run_cleanup()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.branch_sha(), self.release_sha)

    def test_refuses_to_delete_a_branch_that_received_new_commits(self):
        newer_sha = self.advance_checkout()
        self.git(self.repo, "push", "origin", f"HEAD:{RELEASE_REF}")

        result = self.run_cleanup()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("stale info", result.stderr)
        self.assertEqual(self.branch_sha(), newer_sha)


if __name__ == "__main__":
    unittest.main()
