import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from scripts import statusline_engine


class ArgonQuotaDisplayTest(unittest.TestCase):
    def test_regular_gemini_does_not_use_argon_bucket_when_argon_comes_first(self):
        payload = {
            "model": "Gemini Flash",
            "quota": {
                "gemini-argon-wtu-weekly": {"remaining_fraction": 0.8308},
                "gemini-weekly": {"remaining_fraction": 0.9673},
            },
        }
        output = io.StringIO()
        with redirect_stdout(output):
            statusline_engine.render_micro(payload)
        plain = re.sub(r"\x1b\[[0-9;]*[mK]", "", output.getvalue())
        self.assertIn("7D 3%", plain)

    def test_argon_weekly_quota_wins_over_general_gemini_quota(self):
        payload = {
            "model": {"display_name": "Gemini 4 Argon"},
            "quota": {
                "gemini-weekly": {"remaining_fraction": 0.9673},
                "gemini-argon-wtu-weekly": {"remaining_fraction": 0.8308},
            },
        }
        output = io.StringIO()

        with redirect_stdout(output):
            statusline_engine.render_micro(payload)

        self.assertIn("17%", output.getvalue())

    def test_argon_does_not_show_gemini_five_hour_limit(self):
        payload = {
            "model": {"display_name": "Gemini 4 Argon (Medium)"},
            "plan_tier": "Google AI Pro",
            "quota": {
                "3p-5h": {"remaining_fraction": 1},
                "gemini-5h": {"remaining_fraction": 0.8857},
                "gemini-argon-wtu-weekly": {"remaining_fraction": 0.8308},
                "gemini-weekly": {"remaining_fraction": 0.9673},
            },
        }
        for size, render in statusline_engine.RENDERERS.items():
            with self.subTest(size=size):
                output = io.StringIO()
                with redirect_stdout(output):
                    render(payload)
                plain = re.sub(r"\x1b\[[0-9;]*[mK]", "", output.getvalue())
                five_hour = re.search(r"5H[^│\n]*", plain).group()
                self.assertIn("N/A", five_hour)
                self.assertIn("17%", plain)

    def test_argon_and_orchestrator_use_shared_gemini_buckets_when_merged(self):
        quota = {
            "3p-5h": {"remaining_fraction": 1.0},
            "3p-weekly": {"remaining_fraction": 0.0},
            "gemini-5h": {"remaining_fraction": 0.92},
            "gemini-weekly": {"remaining_fraction": 0.98},
        }
        models = (
            "Gemini 4 Argon (Medium)",
            "Gemini 4 Neon (XHigh)",
            "Gemini 4 Carbon (High)",
            "Gemini 4 Hydrogen (High)",
            "Orchestrator (Neon)",
            "Orchestrator (Carbon)",
            "Orchestrator (Argon)",
        )
        for model in models:
            with self.subTest(model=model):
                payload = {"model": {"display_name": model}, "plan_tier": "Google AI Pro", "quota": quota}
                output = io.StringIO()
                with redirect_stdout(output):
                    statusline_engine.render_micro(payload)
                plain = re.sub(r"\x1b\[[0-9;]*[mK]", "", output.getvalue())
                self.assertIn("5H 8%", plain)
                self.assertIn("7D 2%", plain)
                self.assertNotIn("🔥", plain)


class QuotaRefreshTest(unittest.TestCase):
    def test_malformed_cache_timestamps_do_not_blank_the_statusline(self):
        payload = {"model": "Gemini Flash", "quota": {"gemini-weekly": {"remaining_fraction": 0.99}}}
        states = (
            {"ts": None}, {"ts": "bad"}, {"ts": True},
            {"ts": float("nan")}, {"ts": float("inf")},
            {"ts": 0, "retry_after": None}, {"ts": 0, "retry_after": "bad"},
        )
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
            "XDG_CACHE_HOME": directory, "AGY_STATUSLINE_LIVE_QUOTA": "1",
        }), patch.object(statusline_engine.subprocess, "Popen") as spawn:
            cache = statusline_engine._quota_cache_path()
            cache.parent.mkdir(parents=True)
            for state in states:
                with self.subTest(state=state):
                    cache.write_text(json.dumps(state))
                    cache.with_suffix(".lock").unlink(missing_ok=True)
                    spawn.reset_mock()
                    output = io.StringIO()
                    with patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), patch.object(
                        sys, "argv", ["statusline_engine.py", "--size", "micro", "--no-autoshrink"]
                    ), redirect_stdout(output):
                        statusline_engine.main()
                    plain = re.sub(r"\x1b\[[0-9;]*[mK]", "", output.getvalue())
                    self.assertIn("7D 1%", plain)
                    spawn.assert_called_once()

    def test_cached_reset_countdown_ticks_and_expires_without_a_refresh(self):
        now = 1800000000.0
        reset = datetime.fromtimestamp(now + 300, timezone.utc).isoformat()
        with patch.object(statusline_engine.time, "time", return_value=now):
            quota = statusline_engine.parse_usage_quota(
                f"Gemini Models\tFive Hour Limit Remaining\t50%\t{reset}\n"
            )
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
            "XDG_CACHE_HOME": directory, "AGY_STATUSLINE_LIVE_QUOTA": "1",
        }):
            cache = statusline_engine._quota_cache_path()
            cache.parent.mkdir(parents=True)
            cache.write_text(json.dumps({"ts": now, "quota": quota, "retry_after": now + 2000}))
            for elapsed, remaining in ((60, 240), (600, 0)):
                with self.subTest(elapsed=elapsed), patch.object(
                    statusline_engine.time, "time", return_value=now + elapsed
                ):
                    payload = {"model": "Gemini Flash"}
                    statusline_engine.apply_live_quota(payload)
                    _, bucket = statusline_engine.find_quota_buckets(payload)
                    self.assertEqual(remaining, bucket["reset_in_seconds"])

    def test_cached_buckets_win_over_session_aliases_and_keep_missing_limits(self):
        now = time.time()
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
            "XDG_CACHE_HOME": directory, "AGY_STATUSLINE_LIVE_QUOTA": "1",
        }):
            cache = statusline_engine._quota_cache_path()
            cache.parent.mkdir(parents=True)
            cache.write_text(json.dumps({"ts": now, "quota": {"gemini-weekly": {"remaining_fraction": 0.6}}}))
            for key in ("week_gemini", "gemini-weekly"):
                with self.subTest(key=key):
                    payload = {"model": "Gemini Flash", "quota": {
                        key: {"remaining_fraction": 0.99},
                        "five_hour_gemini": {"remaining_fraction": 0.8},
                        "3p-weekly": {"remaining_fraction": 0.1},
                    }}
                    statusline_engine.apply_live_quota(payload)
                    weekly, five_hour = statusline_engine.find_quota_buckets(payload)
                    self.assertEqual("40%", statusline_engine._quota_text(weekly))
                    self.assertEqual("20%", statusline_engine._quota_text(five_hour))
                    payload["model"] = "Claude Sonnet"
                    weekly, _ = statusline_engine.find_quota_buckets(payload)
                    self.assertEqual("90%", statusline_engine._quota_text(weekly))

    def test_merged_live_cache_replaces_stale_session_argon_bucket(self):
        now = time.time()
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
            "XDG_CACHE_HOME": directory, "AGY_STATUSLINE_LIVE_QUOTA": "1",
        }):
            cache = statusline_engine._quota_cache_path()
            cache.parent.mkdir(parents=True)
            cache.write_text(json.dumps({
                "ts": now,
                "quota": {
                    "gemini-weekly": {"remaining_fraction": 0.96},
                    "gemini-5h": {"remaining_fraction": 0.86},
                },
            }))
            payload = {
                "model": {"display_name": "Gemini 4 Argon (Medium)"},
                "plan_tier": "Google AI Pro",
                "quota": {
                    "gemini-argon-wtu-weekly": {"remaining_fraction": 0.70},
                },
            }
            statusline_engine.apply_live_quota(payload)
            weekly, five_hour = statusline_engine.find_quota_buckets(payload)
            self.assertEqual("4%", statusline_engine._quota_text(weekly))
            self.assertEqual("14%", statusline_engine._quota_text(five_hour))

    def test_cli_refresh_replaces_stale_argon_quota_in_rendered_output(self):
        engine = Path(statusline_engine.__file__).resolve()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            agy = root / "agy"
            usage = (
                "Gemini Models\tWeekly Limit Remaining\t97%\t2026-10-22T23:46:51Z\n"
                "Gemini Models\tFive Hour Limit Remaining\t89%\t2026-10-16T04:46:51Z\n"
                "Claude and GPT models\tWeekly Limit Remaining\t100%\t2026-10-23T04:10:35Z\n"
                "Gemini 4 Argon\tGemini 4 Argon Weekly Limit\t69%\t2026-10-23T03:24:21Z\n"
            )
            agy.write_text(
                f"#!{sys.executable}\nimport sys\n"
                "assert sys.argv[sys.argv.index('-p') + 1] == '/usage'\n"
                f"print({usage!r}, end='')\n"
            )
            agy.chmod(0o700)
            env = {
                **os.environ,
                "PATH": str(root) + os.pathsep + os.environ["PATH"],
                "XDG_CACHE_HOME": str(root / "cache"),
                "AGY_STATUSLINE_LIVE_QUOTA": "1",
            }
            payload = {
                "model": "Gemini 4 Argon (Medium)",
                "plan_tier": "Google AI Pro",
                "quota": {
                    "gemini-argon-wtu-weekly": {"remaining_fraction": 0.8962845},
                },
            }
            def render():
                rendered = subprocess.run(
                    [sys.executable, str(engine), "--size", "micro", "--no-autoshrink"],
                    input=json.dumps(payload), env=env, capture_output=True,
                    text=True, check=True, timeout=3,
                )
                return re.sub(r"\x1b\[[0-9;]*[mK]", "", rendered.stdout)

            # The first render draws immediately and starts the real worker.
            self.assertIn("7D 10%", render())
            deadline = time.monotonic() + 3
            plain = render()
            while "7D 31%" not in plain and time.monotonic() < deadline:
                time.sleep(0.02)
                plain = render()
            self.assertIn("7D 31%", plain)
            self.assertIn("5H N/A", plain)

            # A failed refresh must retain the last valid quota, not show zero.
            agy.write_text(f"#!{sys.executable}\nimport sys\nsys.exit(1)\n")
            failed = subprocess.run(
                [sys.executable, str(engine), "--refresh-quota"],
                env=env, capture_output=True, text=True, timeout=3,
            )
            self.assertEqual(1, failed.returncode)
            self.assertIn("7D 31%", render())


class ModelEffortFormattingTest(unittest.TestCase):
    def test_effort_levels_across_styles_and_hydrogen_quota_scoping(self):
        cases = {
            "dots": {
                "Low": "●○○",
                "Medium": "●●○",
                "High": "●●●",
                "XHigh": "●●●+",
                "Max": "●●●⚡",
                "xhigh": "●●●+",
            },
            "bars": {
                "Low": "▰▱▱",
                "Medium": "▰▰▱",
                "High": "▰▰▰",
                "XHigh": "▰▰▰+",
                "Max": "▰▰▰⚡",
            },
            "minimal": {
                "Low": "L",
                "Medium": "M",
                "High": "H",
                "XHigh": "XH",
                "Max": "MAX",
            },
            "original": {
                "Low": "(Low)",
                "Medium": "(Medium)",
                "High": "(High)",
                "XHigh": "(XHigh)",
                "Max": "(Max)",
            },
        }
        for style, mapping in cases.items():
            with patch.dict(os.environ, {"AGY_STATUSLINE_EFFORT_STYLE": style}):
                for level, expected in mapping.items():
                    with self.subTest(style=style, level=level):
                        rendered = statusline_engine.get_model_name(
                            {"model": {"display_name": f"Gemini 4 Hydrogen ({level})"}}
                        )
                        self.assertEqual(f"Gemini 4 Hydrogen {expected}", rendered)

        with patch.dict(os.environ, {"AGY_STATUSLINE_EFFORT_STYLE": "dots"}):
            self.assertEqual(
                "Orchestrator (Argon)",
                statusline_engine.get_model_name({"model": {"display_name": "Orchestrator (Argon)"}}),
            )
            self.assertEqual(
                "Gemini 4 Argon ●●○",
                statusline_engine.get_model_name({"model": {"display_name": "Gemini 4 Argon (Medium)"}}),
            )
            payload = {
                "model": {"display_name": "Gemini 4 Hydrogen (XHigh)"},
                "quota": {
                    "gemini-argon-wtu-weekly": {"remaining_fraction": 0.7},
                    "gemini-weekly": {"remaining_fraction": 0.9},
                    "gemini-5h": {"remaining_fraction": 0.8},
                },
            }
            output = io.StringIO()
            with redirect_stdout(output):
                statusline_engine.render_micro(payload)
            plain = re.sub(r"\x1b\[[0-9;]*[mK]", "", output.getvalue())
            self.assertIn("Gemini 4 Hydrogen ●●●+", plain)
            self.assertIn("5H 20%", plain)
            self.assertIn("7D 10%", plain)


class AgentStateRenderingTest(unittest.TestCase):
    def test_small_uses_distinct_state_emojis_and_large_keeps_labels(self):
        for state, expected_glyph, expected_color in (
            ("working", "✨", statusline_engine.C_CYAN),
            ("tool_use", "🔧", statusline_engine.C_PEACH),
            ("thinking", "🤔", statusline_engine.C_PINK),
            ("reviewing", "👀", statusline_engine.C_LAVENDER),
            ("initializing", "⏳", statusline_engine.C_YELLOW),
            ("authenticating", "🔑", statusline_engine.C_YELLOW),
            ("error", "❌", statusline_engine.C_RED),
        ):
            with self.subTest(size="small", state=state):
                output = io.StringIO()
                with redirect_stdout(output):
                    statusline_engine.render_small({"model": "Gemini 4 Hydrogen (High)", "agent_state": state})
                raw = output.getvalue()
                plain = re.sub(r"\x1b\[[0-9;]*[mK]", "", raw)
                self.assertIn(f"{expected_color}{expected_glyph}{statusline_engine.RESET}", raw)
                self.assertIn(f"Gemini 4 Hydrogen ●●● {expected_glyph} │", plain)
                self.assertNotIn("working", plain.lower())
                self.assertNotIn("thinking", plain.lower())
                self.assertNotIn("reviewing", plain.lower())
                self.assertNotIn("init", plain.lower())
                self.assertNotIn("auth", plain.lower())
                self.assertNotIn("error", plain.lower())
                self.assertNotIn("⚡", plain)

        for state, expected_text in (
            ("working", "✨ State: WORKING"),
            ("tool_use", "🔧 State: WORKING"),
            ("thinking", "🤔 State: THINKING"),
            ("reviewing", "👀 State: REVIEWING"),
            ("initializing", "⏳ State: INIT"),
            ("authenticating", "🔑 State: AUTH"),
            ("error", "❌ State: ERROR"),
            ("", "💤 State: IDLE"),
        ):
            with self.subTest(size="large", state=state):
                output = io.StringIO()
                with redirect_stdout(output):
                    statusline_engine.render_large({"model": "Gemini 4 Hydrogen (High)", "agent_state": state})
                plain = re.sub(r"\x1b\[[0-9;]*[mK]", "", output.getvalue())
                self.assertIn(expected_text, plain)
                self.assertNotIn("⚡", plain)

    def test_pipe_separators_are_dimmed_across_all_sizes(self):
        expected_pipe = f"{statusline_engine.DIM}{statusline_engine.C_SUBTEXT}│{statusline_engine.RESET}"
        payload = {"model": "Gemini 4 Hydrogen (High)", "agent_state": "working", "cycle_mode": "plan"}
        for renderer in (
            statusline_engine.render_micro,
            statusline_engine.render_small,
            statusline_engine.render_medium,
            statusline_engine.render_large,
        ):
            with self.subTest(renderer=renderer.__name__):
                output = io.StringIO()
                with redirect_stdout(output):
                    renderer(payload)
                raw = output.getvalue()
                self.assertIn(expected_pipe, raw)
                self.assertEqual(raw.count("│"), raw.count(expected_pipe))


class OrchestratorDisplayTest(unittest.TestCase):
    def test_orchestrator_uses_distinct_icon_and_compact_labels(self):
        cases = (
            ("Orchestrator (Neon)", {
                "micro": "🎼 Orch (Neon)",
                "small": "🎼 Orchestrator · Neon",
                "medium": "🎼 Orchestrator · Neon",
                "large": "🎼 Model: Orchestrator (Neon)",
            }),
            ("Orchestrator", {
                "micro": "🎼 Orch",
                "small": "🎼 Orchestrator",
                "medium": "🎼 Orchestrator",
                "large": "🎼 Model: Orchestrator",
            }),
        )
        for model_name, expected_by_size in cases:
            payload = {"model": {"display_name": model_name}}
            for size, expected in expected_by_size.items():
                with self.subTest(model=model_name, size=size):
                    output = io.StringIO()
                    with redirect_stdout(output):
                        statusline_engine.RENDERERS[size](payload)
                    plain = re.sub(r"\x1b\[[0-9;]*[mK]", "", output.getvalue())
                    self.assertIn(expected, plain)
                    self.assertNotIn("🤖", plain)

        for size in statusline_engine.RENDERERS:
            with self.subTest(model="Gemini 4 Neon (High)", size=size):
                output = io.StringIO()
                with redirect_stdout(output):
                    statusline_engine.RENDERERS[size]({"model": {"display_name": "Gemini 4 Neon (High)"}})
                plain = re.sub(r"\x1b\[[0-9;]*[mK]", "", output.getvalue())
                self.assertIn("🤖", plain)
                self.assertNotIn("🎼", plain)


def _render(size, payload):
    output = io.StringIO()
    with redirect_stdout(output):
        statusline_engine.RENDERERS[size](payload)
    raw = output.getvalue()
    return raw, re.sub(r"\x1b\[[0-9;]*[mK]", "", raw)


class AgentModeBadgeTest(unittest.TestCase):
    def test_default_auto_mode_stays_quiet_but_switched_modes_show(self):
        for mode, badge, large in (
            ("auto", None, "🎯 Mode: AUTO"),
            ("default", None, "🎯 Mode: DEFAULT"),
            ("", None, "🎯 Mode: DEFAULT"),
            ("plan", "🎯 PLAN", "🎯 Mode: PLAN"),
            ("accept-edits", "🎯 ACCEPT-EDITS", "🎯 Mode: ACCEPT-EDITS"),
        ):
            payload = {"model": "Gemini 4 Hydrogen (High)", "cycle_mode": mode}
            for size in ("small", "medium"):
                with self.subTest(mode=mode, size=size):
                    plain = _render(size, payload)[1]
                    if badge:
                        self.assertIn(badge, plain)
                    else:
                        self.assertNotIn("🎯", plain)
            with self.subTest(mode=mode, size="large"):
                self.assertIn(large, _render("large", payload)[1])


class ResetDayTest(unittest.TestCase):
    def test_no_weekday_without_a_pending_reset(self):
        now = 1800000000.0
        future = now + 3 * 86400
        with patch.object(statusline_engine.time, "time", return_value=now):
            for value in (
                "1970-01-01T00:00:00Z",
                datetime.fromtimestamp(now - 60, timezone.utc).isoformat(),
                "not a time", 0, -5, None, True,
            ):
                with self.subTest(value=value):
                    self.assertEqual("", statusline_engine.format_reset_day(value))
            expected = time.strftime("%a", time.localtime(future))
            self.assertEqual(
                expected,
                statusline_engine.format_reset_day(datetime.fromtimestamp(future, timezone.utc).isoformat()),
            )
            self.assertEqual(expected, statusline_engine.format_reset_day(3 * 86400))

    def test_unused_quota_group_renders_without_a_reset_day(self):
        # agy's /usage reports a group nobody has used yet with an epoch reset.
        untouched = {"remaining_fraction": 1.0, "reset_time": "1970-01-01T00:00:00Z", "reset_in_seconds": 0}
        payload = {
            "model": {"display_name": "Claude Sonnet 4.5"},
            "quota": {"3p-weekly": dict(untouched), "3p-5h": dict(untouched)},
        }
        for size in ("small", "medium", "large"):
            with self.subTest(size=size):
                weekly = re.search(r"7D[^│\n]*", _render(size, payload)[1]).group()
                self.assertIn("0%", weekly)
                self.assertNotIn("(", weekly)

        future = time.time() + 3 * 86400
        payload["quota"]["3p-weekly"]["reset_time"] = datetime.fromtimestamp(future, timezone.utc).isoformat()
        weekly = re.search(r"7D[^│\n]*", _render("small", payload)[1]).group()
        self.assertIn(f"({time.strftime('%a', time.localtime(future))})", weekly)


class AutoShrinkTest(unittest.TestCase):
    def test_terminal_width_from_agy_wins_over_probing(self):
        with patch.object(statusline_engine, "get_terminal_width", return_value=200) as probe:
            for size, width, expected in (
                ("large", 80, "medium"), ("large", 60, "small"),
                ("medium", 40, "micro"), ("small", 120, "small"),
            ):
                with self.subTest(size=size, width=width):
                    self.assertEqual(expected, statusline_engine.maybe_shrink(size, width))
            probe.assert_not_called()
            for missing in (None, 0, -1, "60", True):
                with self.subTest(width=missing):
                    self.assertEqual("large", statusline_engine.maybe_shrink("large", missing))
            self.assertEqual(5, probe.call_count)

    def test_main_shrinks_to_the_width_agy_sends(self):
        payload = {"model": "Gemini 4 Hydrogen (High)", "terminal_width": 60}
        output = io.StringIO()
        with patch.dict(os.environ, {"AGY_STATUSLINE_LIVE_QUOTA": "0"}), patch.object(
            statusline_engine, "get_terminal_width", return_value=200
        ), patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), patch.object(
            sys, "argv", ["statusline_engine.py", "--size", "large"]
        ), redirect_stdout(output):
            os.environ.pop("AGY_STATUSLINE_NO_AUTOSHRINK", None)
            statusline_engine.main()
        plain = re.sub(r"\x1b\[[0-9;]*[mK]", "", output.getvalue())
        self.assertEqual(2, len(plain.splitlines()))
        self.assertIn("🧠 Ctx", plain)


class BankedResetsTest(unittest.TestCase):
    def test_usable_resets_show_in_green_with_count(self):
        payload = {
            "model": "Gemini 4 Hydrogen (High)",
            "banked_resets": {"total_remaining": 2, "claimable_count": 1, "soonest_expire_time": "2026-12-10T00:00:00Z"},
        }
        green, reset = statusline_engine.BOLD + statusline_engine.C_GREEN, statusline_engine.RESET
        for size, expected in (
            ("small", f"{green}🎫2{reset}"),
            ("medium", f"{green}🎫 2 resets{reset}"),
            ("large", f"{green}🎫 2 resets{reset} (1 usable)"),
        ):
            with self.subTest(size=size):
                self.assertIn(expected, _render(size, payload)[0])
        self.assertNotIn("🎫", _render("micro", payload)[1])

    def test_large_keeps_resets_off_its_full_quota_line(self):
        payload = {"model": "Gemini 4 Hydrogen (High)", "banked_resets": {"total_remaining": 1, "claimable_count": 1}}
        lines = _render("large", payload)[1].splitlines()
        self.assertIn("🧠 Context Window", lines[2])
        self.assertIn("🎫 1 reset (1 usable)", lines[2])
        self.assertNotIn("🎫", lines[3])

    def test_held_resets_stay_dim_until_claimable_and_none_hide(self):
        held = {"model": "Gemini 4 Hydrogen (High)", "banked_resets": {"total_remaining": 1, "claimable_count": 0}}
        self.assertIn(f"{statusline_engine.C_SUBTEXT}🎫1{statusline_engine.RESET}", _render("small", held)[0])
        large = _render("large", held)[1]
        self.assertIn("🎫 1 reset", large)
        self.assertNotIn("usable", large)
        for banked in (None, {}, {"total_remaining": 0, "claimable_count": 0}, {"total_remaining": "2"}, "bad"):
            for size in statusline_engine.RENDERERS:
                with self.subTest(banked=banked, size=size):
                    payload = {"model": "Gemini 4 Hydrogen (High)", "banked_resets": banked}
                    self.assertNotIn("🎫", _render(size, payload)[1])


class UsageJsonAndDisabledQuotaTest(unittest.TestCase):
    def test_parse_usage_json_preserves_floats_and_disabled_buckets(self):
        raw = json.dumps({
            "status": "SUCCESS",
            "command": {
                "name": "usage",
                "data": {
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "buckets": [
                                {
                                    "id": "gemini-weekly",
                                    "window": "weekly",
                                    "remaining_fraction": 0.7506,
                                    "reset_time": "2026-12-08T06:45:57Z",
                                },
                                {
                                    "id": "gemini-5h",
                                    "window": "5h",
                                    "remaining_fraction": 0.7208,
                                    "reset_time": "2026-12-04T04:43:16Z",
                                },
                            ],
                        },
                        {
                            "name": "Claude and GPT models",
                            "buckets": [
                                {"id": "3p-weekly", "window": "weekly", "remaining_fraction": 0.0, "reset_time": "2026-12-08T06:45:57Z"},
                                {"id": "3p-5h", "window": "5h", "disabled": True},
                            ],
                        },
                    ]
                },
            },
        })
        quota = statusline_engine.parse_usage_json(raw)
        self.assertAlmostEqual(0.7506, quota["gemini-weekly"]["remaining_fraction"])
        self.assertAlmostEqual(0.7208, quota["gemini-5h"]["remaining_fraction"])
        self.assertEqual({"disabled": True}, quota["3p-5h"])

    def test_disabled_bucket_overrides_stale_session_and_renders_na(self):
        now = time.time()
        tsv = (
            "Claude and GPT models\tWeekly Limit Remaining\t0%\t2026-12-10T00:00:00Z\n"
            "Claude and GPT models\tFive Hour Limit Remaining\tdisabled\t\n"
        )
        parsed = statusline_engine.parse_usage_quota(tsv)
        self.assertEqual({"disabled": True}, parsed["3p-5h"])

        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
            "XDG_CACHE_HOME": directory, "AGY_STATUSLINE_LIVE_QUOTA": "1",
        }):
            cache = statusline_engine._quota_cache_path()
            cache.parent.mkdir(parents=True)
            cache.write_text(json.dumps({"ts": now, "quota": parsed}))
            payload = {
                "model": {"display_name": "Claude Opus 5.5 (High)"},
                "quota": {
                    "3p-5h": {"remaining_fraction": 0.05, "reset_in_seconds": 3600},
                    "five_hour_3p": {"remaining_fraction": 0.05, "reset_in_seconds": 3600},
                    "3p-weekly": {"remaining_fraction": 0.5},
                },
            }
            statusline_engine.apply_live_quota(payload)
            for size in statusline_engine.RENDERERS:
                with self.subTest(size=size):
                    plain = _render(size, payload)[1]
                    five_hour = re.search(r"5H[^│\n]*", plain).group()
                    self.assertIn("N/A", five_hour)
                    self.assertNotIn("(", five_hour)
                    self.assertNotIn("⚠️", five_hour)
                    if size != "micro":
                        self.assertIn("────", five_hour)

    def test_refresh_quota_prefers_agy_usage_json_subcommand(self):
        usage_json = json.dumps({
            "status": "SUCCESS",
            "command": {
                "name": "usage",
                "data": {
                    "groups": [{
                        "name": "Gemini Models",
                        "buckets": [
                            {"id": "gemini-weekly", "window": "weekly", "remaining_fraction": 0.884},
                            {"id": "gemini-5h", "window": "5h", "remaining_fraction": 0.612},
                        ],
                    }]
                },
            },
        })
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            agy = root / "agy"
            agy.write_text(
                f"#!{sys.executable}\nimport sys\n"
                "assert 'usage' in sys.argv and '--json' in sys.argv\n"
                "assert '-p' not in sys.argv\n"
                f"print({usage_json!r})\n"
            )
            agy.chmod(0o700)
            env = {
                **os.environ,
                "PATH": str(root) + os.pathsep + os.environ["PATH"],
                "XDG_CACHE_HOME": str(root / "cache"),
            }
            with patch.dict(os.environ, env, clear=True):
                rc = statusline_engine.refresh_quota()
                self.assertEqual(0, rc)
                cached = json.loads(statusline_engine._quota_cache_path().read_text())
            self.assertAlmostEqual(0.884, cached["quota"]["gemini-weekly"]["remaining_fraction"])
            self.assertAlmostEqual(0.612, cached["quota"]["gemini-5h"]["remaining_fraction"])


if __name__ == "__main__":
    unittest.main()
