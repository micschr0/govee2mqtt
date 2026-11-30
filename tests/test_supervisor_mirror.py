"""Exercise the Supervisor mirror preflight without Docker or network access."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
BASELINE = "d0508859b54b68bb530bb3bf1c2f9dcb70857ed7"
CANDIDATE = "791f4df9cd8af6e998be9f193fcb59d67c57efa0"
STORE_URL = "https://github.com/micschr0/govee2mqtt"


class SupervisorMirrorTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.output = Path(scratch.name) / "source"

    def prepare(self, sha=CANDIDATE, version="2026.11.26"):
        return subprocess.run(
            ["bash", ".github/ci/prepare-store-mirror.sh", str(self.output), str(ROOT),
             BASELINE, "2026.11.25", sha, version],
            cwd=ROOT, capture_output=True, text=True,
        )

    def test_exact_trees_can_be_served_under_the_same_url(self):
        result = self.prepare()
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        mirror = self.output / "qa-store.git"
        environment = dict(
            os.environ, GIT_CONFIG_COUNT="1",
            GIT_CONFIG_KEY_0=f"url.{mirror.as_uri()}.insteadOf",
            GIT_CONFIG_VALUE_0=STORE_URL,
        )

        def advertised_head():
            return subprocess.check_output(
                ["git", "ls-remote", "--symref", STORE_URL, "HEAD", "refs/heads/main"],
                env=environment, text=True,
            ).splitlines()

        self.assertEqual(advertised_head(), [
            "ref: refs/heads/main\tHEAD", f"{BASELINE}\tHEAD",
            f"{BASELINE}\trefs/heads/main",
        ])
        subprocess.run(["git", f"--git-dir={mirror}", "update-ref",
                        "refs/heads/main", CANDIDATE], check=True)
        self.assertIn(f"{CANDIDATE}\trefs/heads/main", advertised_head())
        self.assertEqual(subprocess.check_output(
            ["git", f"--git-dir={mirror}", "rev-parse", "baseline"], text=True
        ).strip(), BASELINE)

    def test_moving_ref_is_rejected(self):
        result = self.prepare(sha="HEAD")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("full commit SHA", result.stderr)

    def test_baseline_version_cannot_be_reused(self):
        result = self.prepare(version="2026.11.25")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("newer than baseline", result.stderr)

    def test_wrong_version_for_exact_tree_is_rejected(self):
        result = self.prepare(version="2026.11.27")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("expected 2026.11.27", result.stderr)


class PaletteOptionsSmokeTest(unittest.TestCase):
    def test_reads_back_both_values_and_preserves_other_options(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            docker = root / "docker"
            docker.write_text("""#!/usr/bin/env bash
set -euo pipefail
case "$*" in
  *'addons/fixture/options --data-binary @-'*)
    jq -ce .options > "$DOCKER_STATE"
    printf '{"result":"ok"}\\n'
    ;;
  *'ha apps restart fixture --no-progress'*) ;;
  *'addons/fixture/info'*)
    jq -c '{result:"ok",data:{state:"started",options:.}}' "$DOCKER_STATE"
    ;;
  *'cat /data/options.json'*)
    if [[ ${STALE_MOUNT:-} ]]; then printf '{}\\n'; else cat "$DOCKER_STATE"; fi
    ;;
  *) exit 2 ;;
esac
""")
            docker.chmod(0o700)
            before = root / "options.json"
            before.write_text(json.dumps({"temperature_scale": "C"}))
            fixture = root / "palette.json"
            fixture.write_text(json.dumps({
                "option": "h60c1_fixture", "activate": ["synthetic color"], "withdraw": [],
            }))
            state = root / "state.json"
            environment = dict(os.environ, PATH=f"{root}:{os.environ['PATH']}",
                               DOCKER_STATE=str(state))
            args = ["bash", ".github/ci/check-candidate-palette-options.sh",
                    "qa", "fixture", str(before), str(fixture)]
            normal = subprocess.run(args, cwd=ROOT, env=environment,
                                    capture_output=True, text=True)
            self.assertEqual(normal.returncode, 0, normal.stderr + normal.stdout)
            self.assertIn("PASS: candidate palette activate", normal.stdout)
            self.assertIn("PASS: candidate palette withdraw", normal.stdout)
            self.assertEqual(json.loads(state.read_text()), {
                "temperature_scale": "C", "h60c1_fixture": [],
            })

            stale = subprocess.run(args, cwd=ROOT, env=dict(environment, STALE_MOUNT="1"),
                                   capture_output=True, text=True)
            self.assertNotEqual(stale.returncode, 0)
            self.assertNotIn("PASS:", stale.stdout)
