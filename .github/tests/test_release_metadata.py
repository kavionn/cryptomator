import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

import yaml


WORKFLOWS = (
    (Path(__file__).resolve().parents[1] / "workflows" / "build-release.yml", "build"),
    (Path(__file__).resolve().parents[1] / "workflows" / "auto-release.yml", "release"),
)
PACKAGE = "package: name='org.cryptomator' versionCode='3263' versionName='3.1.0'"


class ReleaseMetadataTest(unittest.TestCase):
    def setUp(self):
        work = Path(self.enterContext(TemporaryDirectory()))
        self.sdk = work / "sdk"
        self.apk = work / "sample.apk"
        self.apk.touch()
        tools = self.sdk / "build-tools" / "37.0.0"
        tools.mkdir(parents=True)
        for name, body in {
            "apksigner": 'exit "$SIGNATURE_STATUS"',
            "aapt2": 'printf "%s\\n" "$APK_BADGING"',
        }.items():
            tool = tools / name
            tool.write_text("#!/usr/bin/env bash\n" + body + "\n", encoding="utf-8", newline="\n")
            tool.chmod(0o755)

        self.commands = {}
        for workflow_path, job_name in WORKFLOWS:
            config = yaml.load(workflow_path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
            self.commands[workflow_path.name] = next(
                step["run"] for step in config["jobs"][job_name]["steps"] if step["name"] == "Verifikasi APK"
            )

    def verify(self, workflow_name, badging, *, build_type="release", signature_status=0, version="3.1.0"):
        return subprocess.run(
            ["bash", "--noprofile", "--norc", "-e", "-c", self.commands[workflow_name]],
            env=os.environ | {
                "ANDROID_HOME": self.sdk.as_posix(),
                "APK": self.apk.as_posix(),
                "APK_BADGING": badging,
                "BUILD_TYPE": build_type,
                "SIGNATURE_STATUS": str(signature_status),
                "VERSION": version,
            },
            capture_output=True, text=True, encoding="utf-8",
        )

    def test_release_requires_signature_package_version_and_no_debugging(self):
        for workflow_name in self.commands:
            for badging, signature, version, succeeds in (
                (PACKAGE, 0, "3.1.0", True),
                (PACKAGE, 0, "v3.1.0", True),
                (PACKAGE, 1, "3.1.0", False),
                (PACKAGE.replace("org.cryptomator", "org.other"), 0, "3.1.0", False),
                (PACKAGE.replace("3.1.0", "3.2.0-SNAPSHOT"), 0, "3.1.0", False),
                (PACKAGE + "\napplication-debuggable", 0, "3.1.0", False),
            ):
                with self.subTest(workflow=workflow_name, badging=badging, signature=signature, version=version):
                    result = self.verify(
                        workflow_name, badging, signature_status=signature, version=version,
                    )
                    self.assertEqual(result.returncode == 0, succeeds, result.stdout + result.stderr)

    def test_debug_build_can_have_debug_metadata(self):
        badging = PACKAGE.replace("3.1.0", "3.1.0-DEBUG") + "\napplication-debuggable"
        result = self.verify("build-release.yml", badging, build_type="debug")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
