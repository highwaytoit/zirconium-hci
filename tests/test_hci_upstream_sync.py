import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SYNC = "build-scripts/hci-sync-upstream.sh"
MERGER = "build-scripts/hci-merge-packages.py"
MARKER = ".github/upstream-sync.sha"
PACKAGE_FILE = "mkosi.conf.d/fedora/mkosi.conf.d/zirconium.conf"
FLOATING = ("assets", "mkosi.extra/usr/share/zirconium/zdots")
PINNED = "lonicera"


class UpstreamSyncTests(unittest.TestCase):
    def git(self, repo, *args):
        result = subprocess.run(["git", "-C", str(repo), *args], env=self.env,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def write(self, repo, name, content):
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)

    def commit(self, repo, name):
        self.git(repo, "add", "--all", "--", ".",
                 *(f":(top,literal,exclude){path}" for path in (*FLOATING, PINNED)))
        self.git(repo, "commit", "-m", name)
        return self.git(repo, "rev-parse", "HEAD")

    def packages(self, repo, *names):
        self.write(repo, PACKAGE_FILE, "[Content]\nPackages=\n" +
                   "".join(f"    {name}\n" for name in names))

    def gitlinks(self, repo, paths, sha):
        for path in paths:
            self.git(repo, "update-index", "--add", "--cacheinfo", f"160000,{sha},{path}")

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        directory = Path(temp.name)
        self.write(directory, "bin/gh", '#!/bin/sh\ntouch "$SYNC_TEST_GH_CALLED"\nexit 1\n')
        (directory / "bin/gh").chmod(0o755)
        self.gh_called = directory / "gh-called"
        self.env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                        GIT_AUTHOR_NAME="Sync Test", GIT_AUTHOR_EMAIL="sync@example.invalid",
                        GIT_COMMITTER_NAME="Sync Test", GIT_COMMITTER_EMAIL="sync@example.invalid",
                        GIT_ALLOW_PROTOCOL="file", SYNC_BASE_BRANCH="main", SYNC_DRY_RUN="1",
                        PATH=f"{directory / 'bin'}{os.pathsep}{os.environ['PATH']}",
                        SYNC_TEST_GH_CALLED=str(self.gh_called))
        self.dependency = directory / "dependency"
        self.upstream = directory / "upstream"
        self.origin = directory / "origin"
        self.checkout = directory / "checkout"
        for repo in (self.dependency, self.upstream):
            repo.mkdir()
            self.git(repo, "init", "-b", "main")

        commits = []
        for revision in ("baseline", "fork", "upstream", "tracking", "default"):
            self.write(self.dependency, "revision", revision + "\n")
            commits.append(self.commit(self.dependency, revision))
        dep_base, dep_fork, self.dep_upstream, self.dep_tip, _ = commits
        self.git(self.dependency, "branch", "tracking", self.dep_tip)

        for path in (*FLOATING, PINNED):
            for key, value in (("path", path), ("url", str(self.dependency))):
                self.git(self.upstream, "config", "-f", ".gitmodules", f"submodule.{path}.{key}", value)
            if path in FLOATING:
                self.git(self.upstream, "config", "-f", ".gitmodules", f"submodule.{path}.branch", "tracking")
        self.gitlinks(self.upstream, (*FLOATING, PINNED), dep_base)
        self.packages(self.upstream, "base", "hyfetch", "nautilus", "nautilus-python", "shared")
        self.write(self.upstream, "shared.conf", "setting=base\n")
        self.baseline = self.commit(self.upstream, "Accepted upstream")

        self.git(directory, "clone", str(self.upstream), str(self.origin))
        self.gitlinks(self.origin, FLOATING, dep_fork)
        self.packages(self.origin, "base", "shared")
        self.write(self.origin, MARKER, self.baseline + "\n")
        self.write(self.origin, "shared.conf", "setting=fork\n")
        for script in (SYNC, MERGER):
            (self.origin / script).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / script, self.origin / script)
        self.fork = self.commit(self.origin, "HCI changes")
        self.git(self.origin, "branch", "upstream-sync", self.baseline)

        self.gitlinks(self.upstream, (*FLOATING, PINNED), self.dep_upstream)
        self.packages(self.upstream, "base", "hyfetch", "new-upstream", "nautilus", "nautilus-python", "shared")
        self.write(self.upstream, "new-file", "upstream content\n")

    def dry_run(self):
        self.target = self.commit(self.upstream, "Proposed upstream")
        self.git(self.checkout.parent, "clone", str(self.origin), str(self.checkout))
        self.git(self.checkout, "remote", "add", "upstream", str(self.upstream))
        remotes = (self.origin, self.upstream, self.dependency)
        before = [self.git(repo, "for-each-ref", "refs/heads") for repo in remotes]
        result = subprocess.run(["bash", SYNC], cwd=self.checkout, env=self.env,
                                capture_output=True, text=True)
        self.assertEqual(before, [self.git(repo, "for-each-ref", "refs/heads") for repo in remotes])
        self.assertFalse(self.gh_called.exists())
        self.assertEqual(self.git(self.checkout, "rev-parse", "HEAD"), self.fork)
        return result

    def test_floating_gitlinks_use_configured_tips_and_lonicera_uses_upstream_pin(self):
        result = self.dry_run()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("DRY RUN SUCCESS", result.stdout)
        for path in FLOATING:
            self.assertEqual(self.git(self.checkout, "rev-parse", f":{path}"), self.dep_tip)
        self.assertEqual(self.git(self.checkout, "rev-parse", f":{PINNED}"), self.dep_upstream)
        self.assertEqual(self.git(self.checkout / PINNED, "rev-parse", "HEAD"), self.dep_upstream)
        self.assertEqual(self.git(self.checkout, "show", f":{MARKER}"), self.target)
        self.assertEqual(self.git(self.checkout, "show", ":new-file"), "upstream content")
        self.assertEqual(self.git(self.checkout, "show", f":{PACKAGE_FILE}"),
                         "[Content]\nPackages=\n    base\n    new-upstream\n    shared")

    def test_unexpected_conflict_stops_before_advancing_marker(self):
        self.write(self.upstream, "shared.conf", "setting=upstream\n")
        result = self.dry_run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Manual resolution required: shared.conf", result.stderr)
        self.assertEqual(self.git(self.checkout, "show", f":{MARKER}"), self.baseline)

    def test_unapplied_deletion_cannot_pass_with_a_package_conflict(self):
        self.git(self.upstream, "rm", "shared.conf")
        result = self.dry_run()
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("DRY RUN SUCCESS", result.stdout)
        self.assertEqual(self.git(self.checkout, "show", f":{MARKER}"), self.baseline)


if __name__ == "__main__":
    unittest.main()
