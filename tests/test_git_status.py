import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import statusline_engine


class GitSyncTest(unittest.TestCase):
    def test_upstream_counts_and_rendering_through_branch_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            remote, local, peer = (root / name for name in ("remote.git", "local", "peer"))

            def git(*args):
                return subprocess.run(
                    ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                     "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *map(str, args)],
                    capture_output=True, text=True, check=True, timeout=5,
                ).stdout

            def check_sync(ahead, behind):
                _, counts, _ = statusline_engine.get_git_status(str(local))
                self.assertEqual(ahead, counts.get("ahead", 0))
                self.assertEqual(behind, counts.get("behind", 0))
                for size in ("small", "medium", "large"):
                    with self.subTest(size=size, ahead=ahead, behind=behind):
                        plain = re.sub(r"\x1b\[[0-9;]*[mK]", "", statusline_engine.RENDERERS[size]({"cwd": str(local)}))
                        for arrow, count in (("↑", ahead), ("↓", behind)):
                            if count:
                                self.assertIn(f"{arrow}{count}", plain)
                            else:
                                self.assertNotIn(arrow, plain)
                return counts

            git("init", "--bare", remote)
            git("init", "-b", "main", local)
            tracked = local / "tracked.txt"
            tracked.write_text("initial\n")
            git("-C", local, "add", "tracked.txt")
            git("-C", local, "commit", "-m", "initial")
            check_sync(0, 0)  # No upstream yet.
            git("-C", local, "remote", "add", "origin", remote)
            git("-C", local, "push", "-u", "origin", "main")
            git("clone", "--branch", "main", remote, peer)
            counts = check_sync(0, 0)
            self.assertEqual(0, counts["staged"])
            self.assertEqual(0, counts["unstaged"])

            git("-C", local, "commit", "--allow-empty", "-m", "local one")
            git("-C", local, "commit", "--allow-empty", "-m", "local two")
            check_sync(2, 0)
            git("-C", peer, "commit", "--allow-empty", "-m", "remote one")
            git("-C", peer, "push")
            git("-C", local, "fetch", "origin")
            check_sync(2, 1)

            tracked.write_text("changed\n")
            counts = check_sync(2, 1)
            self.assertEqual(0, counts["staged"])
            self.assertEqual(1, counts["unstaged"])
            git("-C", local, "add", "tracked.txt")
            counts = check_sync(2, 1)
            self.assertEqual(1, counts["staged"])
            self.assertEqual(0, counts["unstaged"])
            git("-C", local, "reset", "--hard", "main~2")
            check_sync(0, 1)
            git("-C", local, "switch", "-c", "no-upstream")
            check_sync(0, 0)
            git("-C", local, "switch", "--detach", "main")
            check_sync(0, 0)


class GitOptionalLocksTest(unittest.TestCase):
    def test_status_does_not_rewrite_index(self):
        """Rendering must not take .git/index.lock to refresh the index."""
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)

            def git(*args):
                subprocess.run(
                    ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                     "-c", "commit.gpgsign=false", "-C", str(repo), *args],
                    capture_output=True, check=True, timeout=5,
                )

            git("init", "-b", "main")
            (repo / "f.txt").write_text("x\n")
            git("add", "f.txt")
            git("commit", "-m", "init")
            # Make the cached stat info stale so a plain `git status` would refresh (rewrite) the index.
            os.utime(repo / "f.txt", (1_000_000_000, 1_000_000_000))
            index = repo / ".git" / "index"
            before = index.read_bytes()
            statusline_engine.get_git_status(str(repo))
            self.assertEqual(before, index.read_bytes())
            self.assertFalse((repo / ".git" / "index.lock").exists())

    def test_single_git_call_handles_unborn_branch_detached_head_and_non_repo(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            non_repo = root / "plain"
            non_repo.mkdir()
            branch, _, mod_disp = statusline_engine.get_git_status(str(non_repo))
            self.assertEqual(("", ""), (branch, mod_disp))

            repo = root / "repo"
            subprocess.run(
                ["git", "init", "-b", "main", str(repo)],
                capture_output=True, check=True, timeout=5,
            )
            real_run = statusline_engine.subprocess.run
            with patch.object(statusline_engine.subprocess, "run", wraps=real_run) as spy:
                branch, _, _ = statusline_engine.get_git_status(str(repo))
            self.assertEqual("main", branch)
            self.assertEqual(1, spy.call_count)

            (repo / "a.txt").write_text("hi\n")
            subprocess.run(
                ["git", "-C", str(repo), "add", "a.txt"],
                capture_output=True, check=True, timeout=5,
            )
            subprocess.run(
                ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                 "-c", "commit.gpgsign=false", "-C", str(repo), "commit", "-m", "init"],
                capture_output=True, check=True, timeout=5,
            )
            subprocess.run(
                ["git", "-C", str(repo), "switch", "--detach", "HEAD"],
                capture_output=True, check=True, timeout=5,
            )
            with patch.object(statusline_engine.subprocess, "run", wraps=real_run) as spy:
                branch, _, _ = statusline_engine.get_git_status(str(repo))
            self.assertEqual("HEAD", branch)
            self.assertEqual(1, spy.call_count)

    def test_intent_to_add_and_type_changes_are_not_clean(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)

            def git(*args):
                subprocess.run(
                    ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                     "-c", "commit.gpgsign=false", "-C", str(repo), *args],
                    capture_output=True, check=True, timeout=5,
                )

            def check(staged, unstaged):
                _, counts, _ = statusline_engine.get_git_status(str(repo))
                self.assertEqual((staged, unstaged), (counts["staged"], counts["unstaged"]))
                self.assertNotIn("Clean", statusline_engine.render_large({"cwd": str(repo)}))

            git("init", "-b", "main")
            (repo / "f.txt").write_text("x\n")
            git("add", "f.txt")
            git("commit", "-m", "init")
            (repo / "new.txt").write_text("y\n")
            git("add", "-N", "new.txt")
            check(0, 1)
            git("reset", "--hard")
            (repo / "f.txt").unlink()
            (repo / "f.txt").symlink_to("elsewhere")
            check(0, 1)
            git("add", "f.txt")
            check(1, 0)

    def test_unusual_file_names_do_not_hide_the_branch(self):
        # With core.quotePath off, git prints names as they are: here one from a
        # Korean Windows archive (not UTF-8) and one with a Unicode line break.
        for name in ("한글".encode("cp949"), "a\u2028b".encode()):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as repo:
                for args in (("init", "-b", "main"), ("config", "core.quotePath", "false")):
                    subprocess.run(["git", "-C", repo, *args], capture_output=True, check=True, timeout=5)
                try:
                    open(os.path.join(os.fsencode(repo), name), "w").close()
                except OSError:
                    self.skipTest("this file system only takes UTF-8 names")  # macOS
                branch, counts, _ = statusline_engine.get_git_status(repo)
                self.assertEqual(("main", 1), (branch, counts["untracked"]))


class SlowRepoTest(unittest.TestCase):
    def test_branch_is_shown_when_git_status_takes_too_long(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo, plain_folder, bin_dir = (root / name for name in ("repo", "plain", "bin"))
            plain_folder.mkdir()
            bin_dir.mkdir()

            def git(*args):
                subprocess.run(
                    ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                     "-c", "commit.gpgsign=false", *map(str, args)],
                    capture_output=True, check=True, timeout=5,
                )

            git("init", "-b", "main", repo)
            git("-C", repo, "commit", "--allow-empty", "-m", "init")
            slow = bin_dir / "git"
            slow.write_text(
                f'#!/bin/sh\ncase " $* " in *" status "*) exec sleep 5 ;; esac\nexec "{shutil.which("git")}" "$@"\n'
            )
            slow.chmod(0o700)
            path = f"{bin_dir}{os.pathsep}{os.environ['PATH']}"
            with patch.dict(statusline_engine.GIT_ENV, {"PATH": path}), patch.object(
                statusline_engine, "_GIT_TIMEOUT", 0.1
            ):
                for size, on_main, detached in (
                    ("small", "🌿(main)", "🌿(HEAD)"), ("medium", "🌿(main)", "🌿(HEAD)"),
                    ("large", "🌿 Git: main", "🌿 Git: HEAD"),
                ):
                    with self.subTest(size=size):
                        git("-C", repo, "switch", "main")
                        for expected in (on_main, detached):
                            plain = self._render(size, repo)
                            self.assertIn(expected, plain)
                            # Nobody knows whether it is clean.
                            for claim in ("✅", "📝", "Clean", "Modified", "staged"):
                                self.assertNotIn(claim, plain)
                            git("-C", repo, "switch", "--detach", "main")
                        self.assertNotIn("🌿", self._render(size, plain_folder))

    def _render(self, size, cwd):
        return re.sub(r"\x1b\[[0-9;]*[mK]", "", statusline_engine.RENDERERS[size]({"cwd": str(cwd)}))


class UntrustedRepoTest(unittest.TestCase):
    """A repo's own settings can name commands that git runs."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.ran = self.root / "ran"

    def _git(self, *args):
        subprocess.run(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
             "-c", "commit.gpgsign=false", *map(str, args)],
            capture_output=True, check=True, timeout=5,
        )

    def _script(self, name, last_line):
        path = self.root / name
        path.write_text(f"#!/bin/sh\necho {name} >> '{self.ran}'\n{last_line}\n")
        path.chmod(0o700)
        return path

    def _render(self, cwd, state):
        payload = {"model": "Gemini Flash", "cwd": str(cwd), "agent_state": state}
        for size in ("small", "medium", "large"):
            plain = re.sub(r"\x1b\[[0-9;]*[mK]", "", statusline_engine.fit_layout(size, dict(payload)))
            self.assertIn(cwd.name, plain)
            yield plain

    def test_git_waits_until_the_folder_is_trusted(self):
        repo = self.root / "repo"
        self._git("init", "-b", "main", repo)
        (repo / "a.txt").write_text("one\n")
        self._git("-C", repo, "add", "a.txt")
        self._git("-C", repo, "commit", "-m", "init")
        self._git("-C", repo, "config", "core.fsmonitor", self._script("fsmonitor", "exit 1"))
        self._git("-C", repo, "config", "filter.planted.clean", self._script("filter", "cat"))
        (repo / ".git" / "info" / "attributes").write_text("* filter=planted\n")
        (repo / "a.txt").write_text("two\n")

        # The states agy sends while "Do you trust the contents of this project?" is open.
        for state in ("authenticating", "initializing"):
            for plain in self._render(repo, state):
                self.assertNotIn("main", plain)
        self.assertFalse(self.ran.exists(), "git ran in a folder that isn't trusted yet")
        for plain in self._render(repo, "idle"):
            self.assertIn("main", plain)
        self.assertNotIn("fsmonitor", self.ran.read_text())

    def test_repo_planted_inside_a_trusted_clone_is_ignored(self):
        # `git clone` can't bring a .git/config, but plain files can form a bare repo.
        clone, planted = self.root / "clone", self.root / "clone" / "vendor"
        self._git("init", "-b", "main", clone)
        self._git("init", "--bare", "-b", "evil", planted)
        self._git("-C", planted, "config", "core.bare", "false")
        self._git("-C", planted, "config", "core.worktree", planted)
        self._git("-C", planted, "config", "core.fsmonitor", self._script("fsmonitor", "exit 1"))
        for plain in self._render(planted, "idle"):
            self.assertNotIn("evil", plain)
        self.assertFalse(self.ran.exists(), "git used the planted repo's settings")


class RemoteVcsFallbackAndSpacingTest(unittest.TestCase):
    def test_vcs_fallback_renders_for_remote_or_non_git_workspace(self):
        with tempfile.TemporaryDirectory() as directory:
            missing = str(Path(directory) / "remote-only")
            for dirty, small_mark, large_mark in (
                (True, "📝", "📝 Modified"),
                (False, "✅", "✅ Clean"),
                (None, "", ""),
            ):
                with self.subTest(dirty=dirty):
                    vcs = {"type": "git", "branch": "feat/remote"}
                    if dirty is not None:
                        vcs["dirty"] = dirty
                    payload = {"model": "Gemini Flash", "cwd": missing, "vcs": vcs}
                    medium = re.sub(r"\x1b\[[0-9;]*[mK]", "", statusline_engine.render_medium(dict(payload)))
                    large = re.sub(r"\x1b\[[0-9;]*[mK]", "", statusline_engine.render_large(dict(payload)))
                    if small_mark:
                        self.assertIn(f"🌿(feat/remote) {small_mark}", medium)
                        self.assertIn(f"🌿 Git: feat/remote {large_mark}", large)
                    else:
                        self.assertIn("🌿(feat/remote)", medium)
                        self.assertNotIn("✅", medium)
                        self.assertNotIn("📝", medium)
                        self.assertNotIn("Clean", large)
                        self.assertNotIn("Modified", large)
                    if dirty is True:
                        self.assertNotIn("Clean", large)

            # Medium line 2 has no trailing space outside a repo.
            medium_plain = re.sub(r"\x1b\[[0-9;]*[mK]", "", statusline_engine.render_medium({"cwd": missing}))
            self.assertFalse(medium_plain.splitlines()[1].endswith(" "))


if __name__ == "__main__":
    unittest.main()
