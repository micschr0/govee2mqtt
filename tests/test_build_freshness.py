"""Verify Cargo freshness and the embedded version in disposable repositories."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


BUILD_SCRIPT = (Path(__file__).resolve().parents[1] /
                "govee2mqtt_security_local/local-source/build.rs")


class BuildFreshness(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "local-source"
        (self.source / "src").mkdir(parents=True)
        shutil.copyfile(BUILD_SCRIPT, self.source / "build.rs")
        (self.source / "Cargo.toml").write_text(
            '[package]\nname="freshness-fixture"\nversion="0.1.0"\nedition="2021"\n')
        (self.source / "src/main.rs").write_text(
            'fn main() { println!("{}", env!("GOVEE_CI_TAG")); }\n')
        self.env = os.environ.copy()
        self.env["CARGO_TERM_COLOR"] = "never"
        self.env.pop("GOVEE_CI_TAG", None)
        self.env.pop("CARGO_TARGET_DIR", None)

    def run_command(self, *args, cwd=None, env=None):
        return subprocess.run(args, cwd=cwd or self.source, env=env or self.env,
                              capture_output=True, text=True, check=True)

    def build(self, source=None):
        source = source or self.source
        result = self.run_command("cargo", "build", "--offline", "-vv", cwd=source)
        version = self.run_command(str(source / "target/debug/freshness-fixture"),
                                   cwd=source).stdout.strip()
        return result.stderr, version

    def test_explicit_tag_is_fresh_and_environment_changes_are_observed(self):
        (self.root / "SOURCE_TAG").write_text("store-version\n")
        (self.source / ".tag").write_text("archive-version\n")
        self.env["GOVEE_CI_TAG"] = "store-version"
        self.assertEqual(self.build()[1], "store-version")
        output, version = self.build()
        self.assertNotIn("Dirty freshness-fixture", output)
        self.assertEqual(version, "store-version")
        self.env["GOVEE_CI_TAG"] = "override"
        self.assertEqual(self.build()[1], "override")
        del self.env["GOVEE_CI_TAG"]
        self.assertEqual(self.build()[1], "archive-version")

    def test_git_version_refreshes_after_commit_in_worktree(self):
        self.run_command("git", "init", "-q", cwd=self.root)
        self.run_command("git", "config", "user.email", "test@example.invalid",
                         cwd=self.root)
        self.run_command("git", "config", "user.name", "Test", cwd=self.root)
        self.run_command("git", "add", "local-source", cwd=self.root)
        self.run_command("git", "commit", "-qm", "initial", cwd=self.root)
        worktree = self.root.parent / (self.root.name + "-worktree")
        self.addCleanup(shutil.rmtree, worktree, True)
        self.run_command("git", "worktree", "add", "-qb", "test", str(worktree),
                         cwd=self.root)
        source = worktree / "local-source"
        (worktree / "SOURCE_TAG").write_text("store-version\n")
        first = self.build(source)[1]
        self.assertTrue(first.endswith(self.run_command(
            "git", "rev-parse", "--short=8", "HEAD", cwd=worktree).stdout.strip()))
        self.assertEqual(first, self.build(source)[1])
        self.run_command("git", "commit", "--allow-empty", "-qm", "next",
                         cwd=worktree)
        second = self.build(source)[1]
        self.assertNotEqual(first, second)
        self.assertTrue(second.endswith(self.run_command(
            "git", "rev-parse", "--short=8", "HEAD", cwd=worktree).stdout.strip()))
        self.run_command("git", "pack-refs", "--all", "--prune", cwd=worktree)
        self.build(source)
        self.run_command("git", "commit", "--allow-empty", "-qm", "after packing",
                         cwd=worktree)
        self.assertTrue(self.build(source)[1].endswith(self.run_command(
            "git", "rev-parse", "--short=8", "HEAD", cwd=worktree).stdout.strip()))
        (source / ".tag").write_text("archive-version\n")
        self.assertEqual(self.build(source)[1], "archive-version")
        (source / ".tag").write_text("updated-archive-version\n")
        self.assertEqual(self.build(source)[1], "updated-archive-version")
        self.assertEqual(self.build(source)[1], "updated-archive-version")

    def test_git_dir_change_refreshes_version(self):
        for repo in (self.root / "first", self.root / "second"):
            repo.mkdir()
            self.run_command("git", "init", "-q", cwd=repo)
            self.run_command("git", "config", "user.email", "test@example.invalid", cwd=repo)
            self.run_command("git", "config", "user.name", "Test", cwd=repo)
            self.run_command("git", "commit", "--allow-empty", "-qm", repo.name, cwd=repo)
        self.env["CARGO_TARGET_DIR"] = str(self.root.parent / (self.root.name + "-target"))
        self.addCleanup(shutil.rmtree, self.env["CARGO_TARGET_DIR"], True)
        self.env["GIT_DIR"] = str(self.root / "first/.git")
        self.run_command("cargo", "build", "--offline")
        binary = Path(self.env["CARGO_TARGET_DIR"]) / "debug/freshness-fixture"
        first = self.run_command(str(binary)).stdout.strip()
        self.env["GIT_DIR"] = str(self.root / "second/.git")
        self.run_command("cargo", "build", "--offline")
        second = self.run_command(str(binary)).stdout.strip()
        self.assertNotEqual(first, second)

    def test_git_ceiling_change_refreshes_version(self):
        intermediate = self.root / "nested"
        intermediate.mkdir()
        self.source.rename(intermediate / "local-source")
        self.source = intermediate / "local-source"
        self.run_command("git", "init", "-q", cwd=self.root)
        self.run_command("git", "config", "user.email", "test@example.invalid", cwd=self.root)
        self.run_command("git", "config", "user.name", "Test", cwd=self.root)
        self.run_command("git", "commit", "--allow-empty", "-qm", "initial", cwd=self.root)
        self.env["CARGO_TARGET_DIR"] = str(self.root.parent / (self.root.name + "-target"))
        self.addCleanup(shutil.rmtree, self.env["CARGO_TARGET_DIR"], True)
        self.env["GIT_CEILING_DIRECTORIES"] = str(intermediate)
        self.run_command("cargo", "build", "--offline")
        binary = Path(self.env["CARGO_TARGET_DIR"]) / "debug/freshness-fixture"
        self.assertEqual(self.run_command(str(binary)).stdout.strip(), "")
        del self.env["GIT_CEILING_DIRECTORIES"]
        self.run_command("cargo", "build", "--offline")
        self.assertTrue(self.run_command(str(binary)).stdout.strip().endswith(
            self.run_command("git", "rev-parse", "--short=8", "HEAD").stdout.strip()))

    def test_git_config_environment_change_refreshes_version(self):
        self.run_command("git", "init", "-q", cwd=self.root)
        self.run_command("git", "config", "user.email", "test@example.invalid", cwd=self.root)
        self.run_command("git", "config", "user.name", "Test", cwd=self.root)
        self.env["GIT_AUTHOR_DATE"] = self.env["GIT_COMMITTER_DATE"] = "2024-01-01T00:00:00Z"
        self.run_command("git", "commit", "--allow-empty", "-qm", "original", cwd=self.root)
        original = self.run_command("git", "rev-parse", "HEAD", cwd=self.root).stdout.strip()
        self.env["GIT_AUTHOR_DATE"] = self.env["GIT_COMMITTER_DATE"] = "2020-01-01T00:00:00Z"
        self.run_command("git", "commit", "--allow-empty", "-qm", "replacement", cwd=self.root)
        replacement = self.run_command("git", "rev-parse", "HEAD", cwd=self.root).stdout.strip()
        self.run_command("git", "replace", original, replacement, cwd=self.root)
        self.run_command("git", "checkout", "-q", original, cwd=self.root)
        self.env["CARGO_TARGET_DIR"] = str(self.root.parent / (self.root.name + "-target"))
        self.addCleanup(shutil.rmtree, self.env["CARGO_TARGET_DIR"], True)
        self.env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="core.useReplaceRefs",
                        GIT_CONFIG_VALUE_0="true")
        self.run_command("cargo", "build", "--offline")
        binary = Path(self.env["CARGO_TARGET_DIR"]) / "debug/freshness-fixture"
        self.assertTrue(self.run_command(str(binary)).stdout.startswith("2020.01.01-"))
        self.env["GIT_CONFIG_VALUE_0"] = "false"
        result = self.run_command("cargo", "build", "--offline", "-vv")
        self.assertIn("Dirty freshness-fixture", result.stderr)
        self.assertTrue(self.run_command(str(binary)).stdout.startswith("2024.01.01-"))


if __name__ == "__main__":
    unittest.main()
