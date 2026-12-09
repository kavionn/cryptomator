from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import unittest

import yaml


WORKFLOW = Path(__file__).resolve().parents[1] / "workflows" / "auto-release.yml"


def load_workflow():
    return yaml.load(WORKFLOW.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)


def parse_github_output(path):
    outputs = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            outputs[key] = value
    return outputs


class AutoReleaseCheckTest(unittest.TestCase):
    def setUp(self):
        self.routes = {}
        routes = self.routes

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                status, payload = routes.get(self.path, (404, {"message": "Not Found"}))
                body = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(self.server.server_close)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.shutdown)
        self.api_url = f"http://127.0.0.1:{self.server.server_port}"

        config = load_workflow()
        self.command = next(
            step["run"]
            for step in config["jobs"]["check"]["steps"]
            if step["name"] == "Resolusi versi rilis stabil upstream"
        )

    def run_check(self, *, release_tag="", dry_run="false"):
        work = Path(self.enterContext(TemporaryDirectory()))
        output_file = work / "github_output.txt"
        output_file.touch()
        result = subprocess.run(
            ["bash", "--noprofile", "--norc", "-e", "-c", self.command],
            env=os.environ | {
                "GITHUB_API_URL": self.api_url,
                "GITHUB_OUTPUT": str(output_file),
                "GITHUB_REPOSITORY": "kavionn/cryptomator",
                "GITHUB_TOKEN": "test-token",
                "UPSTREAM_REPO": "cryptomator/android",
                "INPUT_RELEASE_TAG": release_tag,
                "INPUT_DRY_RUN": dry_run,
                "PYTHON_BIN": sys.executable,
            },
            capture_output=True, text=True, encoding="utf-8",
        )
        return result, parse_github_output(output_file)

    def test_detects_new_stable_upstream_release(self):
        self.routes["/repos/cryptomator/android/releases/latest"] = (
            200, {"tag_name": "3.1.0", "draft": False, "prerelease": False},
        )
        self.routes["/repos/kavionn/cryptomator/releases?per_page=100"] = (
            200, [{"tag_name": "3.0.0", "draft": False, "prerelease": False}],
        )

        result, outputs = self.run_check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(outputs, {
            "should_release": "true",
            "version": "3.1.0",
            "make_latest": "true",
            "dry_run": "false",
        })

    def test_skips_when_release_or_tag_already_exists(self):
        self.routes["/repos/cryptomator/android/releases/latest"] = (
            200, {"tag_name": "3.0.0", "draft": False, "prerelease": False},
        )
        self.routes["/repos/kavionn/cryptomator/releases/tags/3.0.0"] = (200, {"tag_name": "3.0.0"})

        result, outputs = self.run_check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(outputs["should_release"], "false")

        self.routes.pop("/repos/kavionn/cryptomator/releases/tags/3.0.0")
        self.routes["/repos/kavionn/cryptomator/git/ref/tags/3.0.0"] = (200, {"ref": "refs/tags/3.0.0"})

        result, outputs = self.run_check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(outputs["should_release"], "false")

    def test_skips_prerelease_draft_and_beta_tags(self):
        for payload in (
            {"tag_name": "3.2.0-beta1", "draft": False, "prerelease": True},
            {"tag_name": "3.2.0-beta1", "draft": False, "prerelease": False},
            {"tag_name": "3.2.0", "draft": True, "prerelease": False},
        ):
            with self.subTest(payload=payload):
                self.routes["/repos/cryptomator/android/releases/latest"] = (200, payload)
                result, outputs = self.run_check()
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(outputs["should_release"], "false")

    def test_backfilling_older_release_sets_make_latest_false(self):
        self.routes["/repos/cryptomator/android/releases/tags/2.1.0"] = (
            200, {"tag_name": "2.1.0", "draft": False, "prerelease": False},
        )
        self.routes["/repos/kavionn/cryptomator/releases?per_page=100"] = (
            200, [
                {"tag_name": "3.0.0", "draft": False, "prerelease": False},
                {"tag_name": "2.0.0", "draft": False, "prerelease": False},
            ],
        )

        result, outputs = self.run_check(release_tag="2.1.0")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(outputs, {
            "should_release": "true",
            "version": "2.1.0",
            "make_latest": "false",
            "dry_run": "false",
        })

    def test_dry_run_allows_testing_existing_release(self):
        self.routes["/repos/cryptomator/android/releases/tags/3.0.0"] = (
            200, {"tag_name": "3.0.0", "draft": False, "prerelease": False},
        )
        self.routes["/repos/kavionn/cryptomator/releases/tags/3.0.0"] = (200, {"tag_name": "3.0.0"})
        self.routes["/repos/kavionn/cryptomator/releases?per_page=100"] = (
            200, [{"tag_name": "3.0.0", "draft": False, "prerelease": False}],
        )

        result, outputs = self.run_check(release_tag="3.0.0", dry_run="true")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(outputs["should_release"], "true")
        self.assertEqual(outputs["dry_run"], "true")

    def test_rejects_invalid_manual_tag_and_api_server_errors(self):
        for bad_tag in ("3.1.0-beta1", "v3.1.0", "../evil"):
            with self.subTest(bad_tag=bad_tag):
                result, _ = self.run_check(release_tag=bad_tag)
                self.assertNotEqual(result.returncode, 0)

        self.routes["/repos/cryptomator/android/releases/latest"] = (
            200, {"tag_name": "3.1.0", "draft": False, "prerelease": False},
        )
        self.routes["/repos/kavionn/cryptomator/releases/tags/3.1.0"] = (500, {"message": "Server Error"})
        result, _ = self.run_check()
        self.assertNotEqual(result.returncode, 0)


class AutoReleasePrepareAndVerifyTest(unittest.TestCase):
    def setUp(self):
        work_dir = Path(self.enterContext(TemporaryDirectory()))
        self.upstream = work_dir / "upstream"
        self.fork = work_dir / "fork"
        self.output_file = work_dir / "github_output.txt"
        self.output_file.touch()

        self.write(self.upstream, "build.gradle", "androidVersionCode = getVersionCode()\nandroidVersionName = '3.1.0-SNAPSHOT'\n")
        self.write(self.upstream, "app/Feature.kt", "object Feature { val version = 1 }\n")
        self.write(self.upstream, "domain/src/main/java/org/cryptomator/domain/usecases/DoLicenseCheck.java", "class DoLicenseCheck { String mode = \"strict\"; }\n")
        self.write(self.upstream, "domain/src/test/java/org/cryptomator/domain/usecases/DoLicenseCheckTest.java", "class DoLicenseCheckTest {}\n")
        self.write(self.upstream, "presentation/src/main/java/org/cryptomator/presentation/licensing/LicenseEnforcer.kt", "class LicenseEnforcer { fun ok() = FlavorConfig.isPremiumFlavor }\n")
        self.write(self.upstream, "data/src/main/java/org/cryptomator/data/repository/UpdateCheckRepositoryImpl.java", "class UpdateCheckRepositoryImpl { String u = \"https://api.cryptomator.org/android/latest-version.json\"; }\n")
        self.write(
            self.upstream,
            "presentation/src/main/java/org/cryptomator/presentation/ui/activity/SettingsActivity.kt",
            "class SettingsActivity {\n  fun title() = \"v1\"\n\n  fun body() = \"ok\"\n\n  fun url() = \"https://cryptomator.org/android/\"\n}\n",
        )
        self.write(self.upstream, "presentation/src/main/java/org/cryptomator/presentation/ui/activity/VaultListActivity.kt", "class VaultListActivity {\n  fun url() = \"https://cryptomator.org/android/\"\n}\n")
        self.write(self.upstream, ".github/workflows/build.yml", "upstream\n")

        self.git(self.upstream, "init", "--initial-branch=develop")
        self.configure_git(self.upstream)
        self.base_commit = self.commit(self.upstream, "Upstream base")
        self.git(self.upstream, "branch", "main", self.base_commit)

        self.git(work_dir, "clone", str(self.upstream), str(self.fork))
        self.configure_git(self.fork)
        self.write(self.fork, "domain/src/main/java/org/cryptomator/domain/usecases/DoLicenseCheck.java", "class DoLicenseCheck { String BYPASS_MAIL = \"user@example.com\"; }\n")
        self.write(self.fork, "domain/src/test/java/org/cryptomator/domain/usecases/DoLicenseCheckTest.java", "class DoLicenseCheckTest { String m = \"user@example.com\"; }\n")
        self.write(self.fork, "presentation/src/main/java/org/cryptomator/presentation/licensing/LicenseEnforcer.kt", "class LicenseEnforcer { fun ok() = FlavorConfig.isPremiumFlavor || FlavorConfig.isApkStoreFlavor }\n")
        self.write(self.fork, "data/src/main/java/org/cryptomator/data/repository/UpdateCheckRepositoryImpl.java", "class UpdateCheckRepositoryImpl { String u = \"https://api.github.com/repos/kavionn/cryptomator/releases/latest\"; }\n")
        self.write(
            self.fork,
            "presentation/src/main/java/org/cryptomator/presentation/ui/activity/SettingsActivity.kt",
            "class SettingsActivity {\n  fun title() = \"v1\"\n\n  fun body() = \"ok\"\n\n  fun url() = \"https://github.com/kavionn/cryptomator/releases/latest\"\n}\n",
        )
        self.write(self.fork, "presentation/src/main/java/org/cryptomator/presentation/ui/activity/VaultListActivity.kt", "class VaultListActivity {\n  fun url() = \"https://github.com/kavionn/cryptomator/releases/latest\"\n}\n")
        self.write(self.fork, ".github/workflows/auto-release.yml", "fork-auto-release\n")
        self.write(self.fork, ".github/tests/test_auto_release.py", "fork-tests\n")
        self.fork_head = self.commit(self.fork, "Apply fork customizations")

        config = load_workflow()
        steps = config["jobs"]["release"]["steps"]
        self.prepare_cmd = next(step["run"] for step in steps if step["name"] == "Siapkan commit rilis dari tag upstream")
        self.verify_cmd = next(step["run"] for step in steps if step["name"] == "Verifikasi patch fork")

    @staticmethod
    def write(repo, path, contents):
        file = repo / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(contents, encoding="utf-8", newline="\n")

    @staticmethod
    def git(repo, *args):
        return subprocess.check_output(
            ["git", *args], cwd=repo, text=True, encoding="utf-8", stderr=subprocess.STDOUT,
        ).strip()

    def configure_git(self, repo):
        self.git(repo, "config", "user.name", "AutoRelease test")
        self.git(repo, "config", "user.email", "autorelease@example.test")
        self.git(repo, "config", "commit.gpgsign", "false")

    def commit(self, repo, message):
        self.git(repo, "add", "--all")
        self.git(repo, "commit", "-m", message)
        return self.git(repo, "rev-parse", "HEAD")

    def run_prepare(self, version):
        return subprocess.run(
            ["bash", "--noprofile", "--norc", "-e", "-c", self.prepare_cmd],
            cwd=self.fork,
            env=os.environ | {
                "VERSION": version,
                "UPSTREAM_URL": self.upstream.as_posix(),
                "GITHUB_OUTPUT": str(self.output_file),
            },
            capture_output=True, text=True, encoding="utf-8",
        )

    def run_verify(self, version):
        return subprocess.run(
            ["bash", "--noprofile", "--norc", "-e", "-c", self.verify_cmd],
            cwd=self.fork,
            env=os.environ | {
                "VERSION": version,
                "GITHUB_REPOSITORY": "kavionn/cryptomator",
            },
            capture_output=True, text=True, encoding="utf-8",
        )

    def test_prepares_release_from_upstream_tag_ahead_of_fork(self):
        self.git(self.upstream, "checkout", "main")
        self.write(self.upstream, "build.gradle", "androidVersionCode = 3263\nandroidVersionName = '3.1.0'\n")
        self.write(self.upstream, "app/Feature.kt", "object Feature { val version = 310 }\n")
        self.write(
            self.upstream,
            "presentation/src/main/java/org/cryptomator/presentation/ui/activity/SettingsActivity.kt",
            "class SettingsActivity {\n  fun title() = \"v3.1.0\"\n\n  fun body() = \"ok\"\n\n  fun url() = \"https://cryptomator.org/android/\"\n}\n",
        )
        tag_commit = self.commit(self.upstream, "Prepare 3.1.0")
        self.git(self.upstream, "tag", "--no-sign", "-a", "3.1.0", "-m", "3.1.0")

        result = self.run_prepare("3.1.0")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        outputs = parse_github_output(self.output_file)
        release_commit = outputs["release_commit"]

        self.assertEqual(self.git(self.fork, "rev-parse", "HEAD"), release_commit)
        self.assertEqual(self.git(self.fork, "show", "-s", "--format=%P", "HEAD"), f"{self.fork_head} {tag_commit}")
        self.assertEqual(self.git(self.fork, "status", "--short"), "")
        self.assertIn("androidVersionName = '3.1.0'", (self.fork / "build.gradle").read_text(encoding="utf-8"))
        self.assertIn("val version = 310", (self.fork / "app/Feature.kt").read_text(encoding="utf-8"))
        settings_text = (self.fork / "presentation/src/main/java/org/cryptomator/presentation/ui/activity/SettingsActivity.kt").read_text(encoding="utf-8")
        self.assertIn('fun title() = "v3.1.0"', settings_text)
        self.assertIn("kavionn/cryptomator/releases/latest", settings_text)
        self.assertEqual((self.fork / ".github/workflows/auto-release.yml").read_text(encoding="utf-8"), "fork-auto-release\n")

        verify = self.run_verify("3.1.0")
        self.assertEqual(verify.returncode, 0, verify.stdout + verify.stderr)

    def test_excludes_unreleased_develop_commits_when_releasing_patch_tag(self):
        # Upstream releases 3.1.1 on main
        self.git(self.upstream, "checkout", "main")
        self.write(self.upstream, "build.gradle", "androidVersionCode = 3264\nandroidVersionName = '3.1.1'\n")
        self.write(self.upstream, "app/Feature.kt", "object Feature { val version = 311 }\n")
        self.commit(self.upstream, "Prepare 3.1.1")
        self.git(self.upstream, "tag", "--no-sign", "-a", "3.1.1", "-m", "3.1.1")

        # Upstream develop moves ahead to 3.2.0-SNAPSHOT with unreleased feature, and fork syncs it
        self.git(self.upstream, "checkout", "develop")
        self.write(self.upstream, "build.gradle", "androidVersionCode = getVersionCode()\nandroidVersionName = '3.2.0-SNAPSHOT'\n")
        self.write(self.upstream, "app/Unreleased320.kt", "object Unreleased320\n")
        self.commit(self.upstream, "Start 3.2.0 development")

        self.git(self.fork, "fetch", "--no-tags", str(self.upstream), "develop")
        self.git(self.fork, "merge", "--no-ff", "-m", "chore: sync upstream", "FETCH_HEAD")

        result = self.run_prepare("3.1.1")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

        self.assertIn("androidVersionName = '3.1.1'", (self.fork / "build.gradle").read_text(encoding="utf-8"))
        self.assertIn("val version = 311", (self.fork / "app/Feature.kt").read_text(encoding="utf-8"))
        self.assertFalse((self.fork / "app/Unreleased320.kt").exists())

        verify = self.run_verify("3.1.1")
        self.assertEqual(verify.returncode, 0, verify.stdout + verify.stderr)

    def test_fails_loudly_on_conflicting_upstream_change(self):
        self.git(self.upstream, "checkout", "main")
        self.write(self.upstream, "build.gradle", "androidVersionCode = 4000\nandroidVersionName = '4.0.0'\n")
        self.write(
            self.upstream,
            "domain/src/main/java/org/cryptomator/domain/usecases/DoLicenseCheck.java",
            "class DoLicenseCheck { int completelyRewritten = 42; }\n",
        )
        self.commit(self.upstream, "Prepare 4.0.0")
        self.git(self.upstream, "tag", "--no-sign", "-a", "4.0.0", "-m", "4.0.0")

        result = self.run_prepare("4.0.0")
        self.assertNotEqual(result.returncode, 0)

    def test_verify_rejects_mismatched_version_or_missing_bypass(self):
        self.write(self.fork, "build.gradle", "androidVersionName = '3.1.0-SNAPSHOT'\n")
        result = self.run_verify("3.1.0")
        self.assertNotEqual(result.returncode, 0)

        self.write(self.fork, "build.gradle", "androidVersionName = '3.1.0'\n")
        self.write(self.fork, "domain/src/main/java/org/cryptomator/domain/usecases/DoLicenseCheck.java", "class DoLicenseCheck {}\n")
        result = self.run_verify("3.1.0")
        self.assertNotEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
