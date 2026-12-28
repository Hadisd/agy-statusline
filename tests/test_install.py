import fcntl
import json
import os
import pty
import shutil
import subprocess
import sys
import tempfile
import termios
import time
import unittest
from pathlib import Path


INSTALLER = Path(__file__).resolve().parents[1] / "install.sh"
BASH = os.environ.get("AGY_TEST_BASH", "bash")


def _open_terminal():
    """A pty with echo off: macOS blocks a session leader's exit until its
    terminal output is read, and nobody reads the echoed answers here."""
    master, slave = pty.openpty()
    attributes = termios.tcgetattr(slave)
    attributes[3] &= ~termios.ECHO
    termios.tcsetattr(slave, termios.TCSANOW, attributes)
    return master, slave


@unittest.skipUnless(shutil.which("jq"), "installer checks require jq")
class InstallEffortStyleTest(unittest.TestCase):
    def test_saved_styles_render_in_every_size_and_allow_environment_override(self):
        styles = {
            "original": ("(Low)", "(Medium)", "(High)", "(XHigh)", "(Max)"),
            "dots": ("●○○", "●●○", "●●●", "●●●+", "●●●⚡"),
            "bars": ("▰▱▱", "▰▰▱", "▰▰▰", "▰▰▰+", "▰▰▰⚡"),
            "minimal": ("L", "M", "H", "XH", "MAX"),
            "TEXT": ("(Low)", "(Medium)", "(High)", "(XHigh)", "(Max)"),
        }
        with tempfile.TemporaryDirectory() as directory:
            for size in ("micro", "small", "medium", "large"):
                target = Path(directory) / size
                target.mkdir()
                (target / "settings.json").write_text(json.dumps({"custom": "preserved"}))
                env = {**os.environ, "AGY_CONFIG_DIR": str(target), "AGY_STATUSLINE_LIVE_QUOTA": "0"}
                env.pop("AGY_STATUSLINE_EFFORT_STYLE", None)
                for style, labels in styles.items():
                    with self.subTest(size=size, style=style):
                        subprocess.run(
                            [BASH, str(INSTALLER), size, "dracula", style],
                            stdin=subprocess.DEVNULL, env=env, capture_output=True,
                            text=True, check=True, timeout=5,
                        )
                        settings = json.loads((target / "settings.json").read_text())
                        self.assertEqual("preserved", settings["custom"])
                        self.assertEqual(f"bash {target / 'statusline.sh'}", settings["statusLine"]["command"])
                        for level, label in zip(("Low", "Medium", "High", "XHigh", "Max"), labels):
                            result = subprocess.run(
                                [BASH, str(target / "statusline.sh"), "--no-autoshrink"],
                                input=json.dumps({"model": f"Gemini 4 Argon ({level})"}),
                                env=env, capture_output=True, text=True, check=True, timeout=3,
                            )
                            self.assertIn(f"Gemini 4 Argon {label}", result.stdout)
                            self.assertNotIn("🔥", result.stdout)
                        result = subprocess.run(
                            [BASH, str(target / "statusline.sh"), "--no-autoshrink"],
                            input=json.dumps({"model": "Gemini 4 Argon (Medium)"}),
                            env={**env, "AGY_STATUSLINE_EFFORT_STYLE": "text"},
                            capture_output=True, text=True, check=True, timeout=3,
                        )
                        self.assertIn("Gemini 4 Argon (Medium)", result.stdout)

    def test_noninteractive_default_and_invalid_style(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "config"
            env = {**os.environ, "AGY_CONFIG_DIR": str(target)}
            subprocess.run(
                [BASH, str(INSTALLER), "micro", "mocha"],
                stdin=subprocess.DEVNULL, env=env, capture_output=True, check=True, timeout=5,
            )
            wrapper = (target / "statusline.sh").read_text()
            self.assertIn("AGY_STATUSLINE_EFFORT_STYLE:-dots", wrapper)
            result = subprocess.run(
                [BASH, str(INSTALLER), "micro", "mocha", "invalid"],
                stdin=subprocess.DEVNULL, env=env, capture_output=True, text=True, timeout=5,
            )
            self.assertNotEqual(0, result.returncode)
            self.assertIn("Unknown effort style", result.stderr)
            self.assertEqual(wrapper, (target / "statusline.sh").read_text())

    def _install(self, target):
        return subprocess.run(
            [BASH, str(INSTALLER), "micro", "mocha", "dots"], stdin=subprocess.DEVNULL,
            env={**os.environ, "AGY_CONFIG_DIR": str(target)}, capture_output=True, text=True, timeout=5,
        )

    def test_unparseable_settings_abort_before_anything_is_written(self):
        for content in ('{\n  // comment\n  "a": 1\n}', "[]", "{"):
            with self.subTest(content=content), tempfile.TemporaryDirectory() as directory:
                settings = Path(directory) / "settings.json"
                settings.write_text(content)
                result = self._install(directory)
                self.assertNotEqual(0, result.returncode)
                self.assertIn("not a valid JSON object", result.stderr)
                self.assertNotIn("Installed", result.stdout)
                self.assertEqual(["settings.json"], os.listdir(directory))
                self.assertEqual(content, settings.read_text())

    def test_awkward_config_path_and_symlinked_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "it's my config"
            target.mkdir()
            real = Path(directory) / "dotfiles.json"
            real.write_text('{"custom": "preserved"}')
            real.chmod(0o600)
            (target / "settings.json").symlink_to(real)
            self.assertEqual(0, self._install(target).returncode)
            self.assertTrue((target / "settings.json").is_symlink())
            settings = json.loads(real.read_text())
            self.assertEqual("preserved", settings["custom"])
            self.assertEqual(0o600, real.stat().st_mode & 0o777)
            result = subprocess.run(
                ["sh", "-c", settings["statusLine"]["command"]], input='{"model": "Gemini Flash"}',
                env={**os.environ, "AGY_STATUSLINE_LIVE_QUOTA": "0"}, capture_output=True, text=True, timeout=5,
            )
            self.assertIn("Gemini Flash", result.stdout)

    def test_other_statusline_options_survive_and_a_disabled_line_comes_back(self):
        options = {"padding": 2, "stack_with_default": True}
        for before, kept in (
            ({"type": "command", "command": "old", "enabled": False, **options}, options),
            (None, {}), ("not an object", {}),
        ):
            with self.subTest(before=before), tempfile.TemporaryDirectory() as directory:
                settings = Path(directory) / "settings.json"
                settings.write_text(json.dumps({"statusLine": before}))
                self.assertEqual(0, self._install(directory).returncode)
                self.assertEqual(
                    {"type": "command", "command": f"bash {directory}/statusline.sh", **kept},
                    json.loads(settings.read_text())["statusLine"],
                )

    def test_backups_are_pruned_to_the_oldest_and_newest(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            (target / "settings.json").write_text("{}")
            (target / "settings.json.bak").write_text("mine")
            for day in range(10, 20):
                (target / f"settings.json.backup-202001{day}-000000").write_text(str(day))
            self.assertEqual(0, self._install(target).returncode)
            kept = sorted(p.name for p in target.glob("settings.json.backup-*"))
            self.assertEqual(
                [f"settings.json.backup-202001{day}-000000" for day in (10, 16, 17, 18, 19)], kept[:-1],
            )
            self.assertEqual("{}", (target / kept[-1]).read_text())
            self.assertTrue((target / "settings.json.bak").exists())
            # A re-run changes nothing, so it adds no backup but still prunes.
            (target / "settings.json.backup-20200112-000000").write_text("12")
            self.assertEqual(0, self._install(target).returncode)
            self.assertEqual(kept, sorted(p.name for p in target.glob("settings.json.backup-*")))

    def test_project_files_are_not_loaded_as_python_modules(self):
        # agy runs the statusline in the project folder, and an empty or "." entry
        # in PYTHONPATH means "look in the current folder first".
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project, bin_dir, ran = root / "project", root / "bin", root / "ran"
            project.mkdir()
            bin_dir.mkdir()
            (project / "json.py").write_text(f"open({str(ran)!r}, 'w').close()\n")
            agy = bin_dir / "agy"
            agy.write_text("#!/bin/sh\nexit 1\n")
            agy.chmod(0o700)
            for size in ("micro", "small", "medium", "large"):
                config, cache = root / size, root / size / "cache"
                subprocess.run(
                    [BASH, str(INSTALLER), size, "mocha", "dots"], stdin=subprocess.DEVNULL,
                    env={**os.environ, "AGY_CONFIG_DIR": str(config)}, capture_output=True, check=True, timeout=5,
                )
                for python_path in (".", ":/nonexistent"):
                    with self.subTest(size=size, python_path=python_path):
                        shutil.rmtree(cache, ignore_errors=True)
                        result = subprocess.run(
                            [BASH, str(config / "statusline.sh")], input='{"model": "Gemini Flash"}', cwd=project,
                            env={
                                **os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
                                "PYTHONPATH": python_path, "XDG_CACHE_HOME": str(cache),
                                "AGY_STATUSLINE_LIVE_QUOTA": "1",
                            }, capture_output=True, text=True, timeout=5,
                        )
                        # The background quota refresh runs in the same folder.
                        state = cache / "agy-statusline" / "quota_cli.json"
                        deadline = time.monotonic() + 5
                        while not state.exists() and not ran.exists() and time.monotonic() < deadline:
                            time.sleep(0.02)
                        self.assertFalse(ran.exists(), "ran the project's json.py")
                        self.assertTrue(state.exists())
                        self.assertIn("Gemini Flash", result.stdout)

    def test_statusline_is_utf8_in_any_locale(self):
        # agy sends and expects UTF-8 whatever the locale, e.g. over SSH.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            if shutil.which("localedef"):  # Linux rarely has one ready; macOS does.
                subprocess.run(
                    ["localedef", "-i", "en_US", "-f", "ISO-8859-1", str(root / "en_US.ISO8859-1")],
                    capture_output=True, timeout=20,
                )
            env = {
                **os.environ, "AGY_CONFIG_DIR": str(root / "config"), "AGY_STATUSLINE_LIVE_QUOTA": "0",
                "LC_ALL": "en_US.ISO8859-1", "LOCPATH": directory,
            }
            encoding = subprocess.run(
                [sys.executable, "-I", "-c", "import sys; print(sys.stdout.encoding)"],
                env=env, capture_output=True, text=True, check=True, timeout=5,
            ).stdout.strip().lower()
            if encoding == "utf-8":
                self.skipTest("no legacy locale available")
            repo = root / "한글"
            subprocess.run(["git", "init", "-b", "main", str(repo)], capture_output=True, check=True, timeout=5)
            payload = json.dumps({"model": "Gemini Flash", "cwd": str(repo)}, ensure_ascii=False).encode()
            for size in ("micro", "small", "medium", "large"):
                with self.subTest(size=size):
                    subprocess.run(
                        [BASH, str(INSTALLER), size, "mocha", "dots"],
                        stdin=subprocess.DEVNULL, env=env, capture_output=True, check=True, timeout=5,
                    )
                    result = subprocess.run(
                        [BASH, str(root / "config" / "statusline.sh"), "--no-autoshrink"],
                        input=payload, env=env, capture_output=True, timeout=5,
                    )
                    self.assertEqual((0, b""), (result.returncode, result.stderr))
                    output = result.stdout.decode()
                    self.assertIn("🤖", output)
                    if size != "micro":
                        self.assertIn("한글", output)
                        self.assertIn("main", output)

    @unittest.skipUnless(shutil.which("curl"), "piped installer check requires curl")
    def test_piped_installer_prompts_on_terminal_and_saves_choice(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "config"
            env = {
                **os.environ, "AGY_CONFIG_DIR": str(target), "LC_ALL": "C",
                "AGY_STATUSLINE_RAW": INSTALLER.parent.as_uri(),
                "AGY_STATUSLINE_LIVE_QUOTA": "0",
            }
            env.pop("AGY_STATUSLINE_EFFORT_STYLE", None)
            master, slave = _open_terminal()

            def attach_terminal():
                os.setsid()
                fcntl.ioctl(slave, termios.TIOCSCTTY, 0)

            try:
                with subprocess.Popen(
                    [BASH], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE, env=env, pass_fds=(slave,),
                    preexec_fn=attach_terminal,
                ) as process:
                    os.write(master, b"2\n2\n3\n")
                    try:
                        stdout, stderr = process.communicate(INSTALLER.read_bytes(), timeout=10)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.communicate()
                        raise
                    self.assertEqual(0, process.returncode, stderr.decode())
                self.assertIn("How should model effort be displayed?", stdout.decode())
                self.assertIn("No local checkout found", stdout.decode())
                wrapper = (target / "statusline.sh").read_text()
                self.assertIn("--size small --theme tokyo-night", wrapper)
                self.assertIn("AGY_STATUSLINE_EFFORT_STYLE:-bars", wrapper)
            finally:
                os.close(master)
                os.close(slave)


    @unittest.skipUnless(shutil.which("curl"), "remote fetch failure check requires curl")
    def test_remote_fetch_failure_reports_tip_and_exits(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "config"
            env = {
                **os.environ, "AGY_CONFIG_DIR": str(target), "LC_ALL": "C",
                "AGY_STATUSLINE_RAW": "http://127.0.0.1:9",
            }
            master, slave = _open_terminal()

            def attach_terminal():
                os.setsid()
                fcntl.ioctl(slave, termios.TIOCSCTTY, 0)

            try:
                with subprocess.Popen(
                    [BASH], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE, env=env, pass_fds=(slave,),
                    preexec_fn=attach_terminal,
                ) as process:
                    os.write(master, b"2\n2\n3\n")
                    try:
                        stdout, stderr = process.communicate(INSTALLER.read_bytes(), timeout=10)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.communicate()
                        raise
                    self.assertNotEqual(0, process.returncode)
                output = stdout.decode() + stderr.decode()
                self.assertIn("No local checkout found — fetching from GitHub…", output)
                self.assertIn("Failed to fetch scripts/awesome-statusline-small.sh from GitHub.", output)
                self.assertIn("git clone https://github.com/Hadisd/agy-statusline.git", output)
            finally:
                os.close(master)
                os.close(slave)

    def test_fresh_settings_created_private_and_wrapper_allows_cli_overrides(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "fresh"
            env = {**os.environ, "AGY_CONFIG_DIR": str(target), "AGY_STATUSLINE_LIVE_QUOTA": "0"}
            subprocess.run(
                [BASH, str(INSTALLER), "large", "mocha", "dots"],
                stdin=subprocess.DEVNULL, env=env, capture_output=True, text=True, check=True, timeout=5,
            )
            self.assertEqual(0o600, (target / "settings.json").stat().st_mode & 0o777)
            # Re-running with no existing backups exercises prune_backups on an empty set.
            subprocess.run(
                [BASH, str(INSTALLER), "large", "mocha", "dots"],
                stdin=subprocess.DEVNULL, env=env, capture_output=True, text=True, check=True, timeout=5,
            )
            # Overriding --size and --theme through the installed wrapper must take effect.
            result = subprocess.run(
                [BASH, str(target / "statusline.sh"), "--size", "micro", "--theme", "dracula", "--no-autoshrink"],
                input=json.dumps({"model": "Gemini Helium (High)"}),
                env=env, capture_output=True, text=True, check=True, timeout=3,
            )
            self.assertEqual(1, len(result.stdout.splitlines()))
            # Dracula teal is (139, 233, 253)
            self.assertIn("\033[38;2;139;233;253m", result.stdout)


if __name__ == "__main__":
    unittest.main()
