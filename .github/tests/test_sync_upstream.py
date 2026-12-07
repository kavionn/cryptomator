import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

import yaml


WORKFLOW = Path(__file__).resolve().parents[1] / "workflows" / "sync-upstream.yml"
FORK_FILES = (
    "domain/src/main/java/org/cryptomator/domain/usecases/DoLicenseCheck.java",
    "domain/src/test/java/org/cryptomator/domain/usecases/DoLicenseCheckTest.java",
    "presentation/src/main/java/org/cryptomator/presentation/licensing/LicenseEnforcer.kt",
)


class SyncUpstreamTest(unittest.TestCase):
    def setUp(self):
        work_dir = Path(self.enterContext(TemporaryDirectory()))
        self.fork = work_dir / "fork"
        self.upstream = work_dir / "upstream"
        self.origin = work_dir / "origin.git"
        self.write(self.fork, ".github/workflows/build.yml", "base\n")
        self.write(self.fork, ".github/workflows/retired.yml", "base\n")
        self.write(self.fork, "app.txt", "base\n")
        for path in FORK_FILES:
            self.write(self.fork, path, "base\n")
        self.git(self.fork, "init", "--initial-branch=develop")
        self.configure_git(self.fork)
        self.commit(self.fork, "Base")
        self.git(work_dir, "clone", str(self.fork), str(self.upstream))
        self.configure_git(self.upstream)

        self.write(self.fork, ".github/workflows/retired.yml", "fork\n")
        self.write(self.fork, ".github/workflows/sync-upstream.yml", "fork\n")
        for path in FORK_FILES:
            self.write(self.fork, path, "fork\n")
        self.fork_tip = self.commit(self.fork, "Fork changes")
        self.git(work_dir, "clone", "--bare", str(self.fork), str(self.origin))
        self.git(self.fork, "remote", "add", "origin", str(self.origin))
        self.git(
            self.fork, "config", f"url.{self.upstream.as_posix()}.insteadOf",
            "https://github.com/cryptomator/android.git",
        )

    @staticmethod
    def write(repo, path, contents):
        file = repo / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(contents, encoding="utf-8")

    @staticmethod
    def git(repo, *args):
        return subprocess.check_output(
            ["git", *args], cwd=repo, text=True, encoding="utf-8", stderr=subprocess.STDOUT,
        ).strip()

    def configure_git(self, repo):
        self.git(repo, "config", "user.name", "Sync test")
        self.git(repo, "config", "user.email", "sync@example.test")
        self.git(repo, "config", "commit.gpgsign", "false")

    def commit(self, repo, message):
        self.git(repo, "add", "--all")
        self.git(repo, "commit", "-m", message)
        return self.git(repo, "rev-parse", "HEAD")

    def run_workflow(self, upstream_branch="develop"):
        workflow = yaml.load(WORKFLOW.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
        expressions = {"${{ inputs.upstream_branch || 'develop' }}": upstream_branch}
        for step in workflow["jobs"]["sync"]["steps"]:
            if "run" not in step:
                continue
            env = os.environ | {name: expressions[value] for name, value in step.get("env", {}).items()}
            result = subprocess.run(
                ["bash", "--noprofile", "--norc", "-e", "-c", step["run"]],
                cwd=self.fork, env=env, capture_output=True, text=True, encoding="utf-8",
            )
            if result.returncode:
                break
        return result

    def test_sync_preserves_fork_files_and_merges_upstream_code(self):
        self.write(self.upstream, ".github/workflows/build.yml", "updated\n")
        self.write(self.upstream, ".github/workflows/added.yml", "upstream\n")
        (self.upstream / ".github/workflows/retired.yml").unlink()
        (self.upstream / FORK_FILES[1]).unlink()
        self.write(self.upstream, FORK_FILES[0], "upstream\n")
        self.write(self.upstream, "app.txt", "upstream\n")
        upstream_tip = self.commit(self.upstream, "Update upstream branch")

        result = self.run_workflow()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(
            self.git(self.origin, "diff", "--name-only", self.fork_tip, "develop", "--", ".github/workflows/"),
            "",
        )
        for path in FORK_FILES:
            self.assertEqual(self.git(self.origin, "show", f"develop:{path}"), "fork")
        self.assertEqual(self.git(self.origin, "show", "develop:app.txt"), "upstream")
        self.assertEqual(
            self.git(self.origin, "show", "-s", "--format=%P", "develop"),
            f"{self.fork_tip} {upstream_tip}",
        )

        merged_tip = self.git(self.origin, "rev-parse", "develop")
        result = self.run_workflow()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.git(self.origin, "rev-parse", "develop"), merged_tip)

    def test_manual_branch_cannot_fast_forward_to_upstream_workflows(self):
        base = self.git(self.upstream, "rev-parse", "HEAD")
        self.git(self.fork, "checkout", "-b", "sync-release", base)
        self.git(self.upstream, "checkout", "-b", "release")
        self.write(self.upstream, ".github/workflows/build.yml", "updated\n")
        self.write(self.upstream, "app.txt", "release\n")
        upstream_tip = self.commit(self.upstream, "Update release branch")

        result = self.run_workflow(upstream_branch="release")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.git(self.origin, "show", "sync-release:app.txt"), "release")
        self.assertEqual(self.git(self.origin, "show", "sync-release:.github/workflows/build.yml"), "base")
        self.assertEqual(
            self.git(self.origin, "show", "-s", "--format=%P", "sync-release"),
            f"{base} {upstream_tip}",
        )

    def test_unresolved_source_conflict_does_not_push(self):
        self.write(self.fork, "app.txt", "fork\n")
        fork_tip = self.commit(self.fork, "Modify source in fork")
        self.git(self.fork, "push", "origin", "develop")
        (self.upstream / "app.txt").unlink()
        self.commit(self.upstream, "Delete source upstream")

        result = self.run_workflow()
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("app.txt", result.stdout + result.stderr)
        self.assertEqual(self.git(self.origin, "rev-parse", "develop"), fork_tip)


if __name__ == "__main__":
    unittest.main()
