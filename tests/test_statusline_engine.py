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
            print(statusline_engine.render_micro(payload))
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
            print(statusline_engine.render_micro(payload))

        self.assertIn("16%", output.getvalue())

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
                    print(render(payload))
                plain = re.sub(r"\x1b\[[0-9;]*[mK]", "", output.getvalue())
                five_hour = re.search(r"5H[^│\n]*", plain).group()
                self.assertIn("N/A", five_hour)
                self.assertIn("16%", plain)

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
                    print(statusline_engine.render_micro(payload))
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
            usage = json.dumps({"command": {"data": {"groups": [
                {"name": "Gemini Models", "buckets": [
                    {"id": "gemini-weekly", "remaining_fraction": 0.97, "reset_time": "2099-10-22T23:46:51Z"},
                    {"id": "gemini-5h", "remaining_fraction": 0.89, "reset_time": "2099-10-16T04:46:51Z"},
                ]},
                {"name": "Claude and GPT models", "buckets": [{"id": "3p-weekly", "remaining_fraction": 1}]},
                {"name": "Gemini 4 Argon", "buckets": [
                    {"id": "gemini-argon-wtu-weekly", "remaining_fraction": 0.69, "reset_time": "2099-10-23T03:24:21Z"},
                ]},
                {"name": "A group without limits"},
            ]}}})
            agy.write_text(f"#!{sys.executable}\nprint({usage!r})\n")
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
            # It also must not start agy again: each start costs seconds of CPU time.
            agy.write_text(f"#!{sys.executable}\nimport sys\nprint('called', file=open({str(root / 'calls')!r}, 'a'))\nsys.exit(1)\n")
            failed = subprocess.run(
                [sys.executable, str(engine), "--refresh-quota"],
                env=env, capture_output=True, text=True, timeout=3,
            )
            self.assertEqual(1, failed.returncode)
            self.assertEqual("called\n", (root / "calls").read_text())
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
                print(statusline_engine.render_micro(payload))
            plain = re.sub(r"\x1b\[[0-9;]*[mK]", "", output.getvalue())
            self.assertIn("Gemini 4 Hydrogen ●●●+", plain)
            self.assertIn("5H 20%", plain)
            self.assertIn("7D 10%", plain)


class AgentStateRenderingTest(unittest.TestCase):
    def test_small_uses_distinct_state_emojis_and_large_keeps_labels(self):
        for state, expected_glyph, expected_color in (
            ("working", "✨", statusline_engine.C_CYAN),
            ("tool_use", "🔧", statusline_engine.C_PEACH),
            ("reviewing", "👀", statusline_engine.C_LAVENDER),
            ("initializing", "⏳", statusline_engine.C_YELLOW),
            ("authenticating", "🔑", statusline_engine.C_YELLOW),
            ("error", "❌", statusline_engine.C_RED),
        ):
            with self.subTest(size="small", state=state):
                output = io.StringIO()
                with redirect_stdout(output):
                    print(statusline_engine.render_small({"model": "Gemini 4 Hydrogen (High)", "agent_state": state}))
                raw = output.getvalue()
                plain = re.sub(r"\x1b\[[0-9;]*[mK]", "", raw)
                self.assertIn(f"{expected_color}{expected_glyph}{statusline_engine.RESET}", raw)
                self.assertIn(f"Gemini 4 Hydrogen ●●● {expected_glyph} │", plain)
                self.assertNotIn("working", plain.lower())
                self.assertNotIn("reviewing", plain.lower())
                self.assertNotIn("init", plain.lower())
                self.assertNotIn("auth", plain.lower())
                self.assertNotIn("error", plain.lower())
                self.assertNotIn("⚡", plain)

        for state, expected_text in (
            ("working", "✨ State: WORKING"),
            ("tool_use", "🔧 State: WORKING"),
            ("reviewing", "👀 State: REVIEWING"),
            ("initializing", "⏳ State: INIT"),
            ("authenticating", "🔑 State: AUTH"),
            ("error", "❌ State: ERROR"),
            ("", "💤 State: IDLE"),
        ):
            with self.subTest(size="large", state=state):
                output = io.StringIO()
                with redirect_stdout(output):
                    print(statusline_engine.render_large({"model": "Gemini 4 Hydrogen (High)", "agent_state": state}))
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
                    print(renderer(payload))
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
                        print(statusline_engine.RENDERERS[size](payload))
                    plain = re.sub(r"\x1b\[[0-9;]*[mK]", "", output.getvalue())
                    self.assertIn(expected, plain)
                    self.assertNotIn("🤖", plain)

        for size in statusline_engine.RENDERERS:
            with self.subTest(model="Gemini 4 Neon (High)", size=size):
                output = io.StringIO()
                with redirect_stdout(output):
                    print(statusline_engine.RENDERERS[size]({"model": {"display_name": "Gemini 4 Neon (High)"}}))
                plain = re.sub(r"\x1b\[[0-9;]*[mK]", "", output.getvalue())
                self.assertIn("🤖", plain)
                self.assertNotIn("🎼", plain)


def _render(size, payload):
    raw = statusline_engine.RENDERERS[size](payload)
    return raw, re.sub(r"\x1b\[[0-9;]*[mK]", "", raw)


class AgentModeBadgeTest(unittest.TestCase):
    def test_default_auto_mode_stays_quiet_but_switched_modes_show(self):
        for mode, badge, large in (
            ("auto", None, "🎯 Mode: AUTO"),
            ("default", None, "🎯 Mode: REQUEST REVIEW"),
            ("", None, "🎯 Mode: REQUEST REVIEW"),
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

    def test_other_fields_do_not_name_the_mode(self):
        for field in ("mode", "output_style", "execution_mode"):
            with self.subTest(field=field):
                self.assertEqual("", statusline_engine.resolve_execution_mode({field: "concise"}))

    def test_recent_plan_file_does_not_imply_a_mode(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(
            statusline_engine.Path, "home", return_value=Path(directory)
        ):
            conversation = Path(directory) / ".gemini" / "antigravity-cli" / "brain" / "abc"
            logs = conversation / ".system_generated" / "logs"
            logs.mkdir(parents=True)
            for folder in (conversation, logs.parent):
                (folder / "my_plan.md").write_text("plan")
            for transcript in ({}, {"transcript_path": str(logs / "transcript.jsonl")}):
                with self.subTest(transcript=transcript):
                    payload = {"conversation_id": "abc", **transcript}
                    self.assertEqual(statusline_engine.resolve_execution_mode(payload), "")


class ResetTimeTest(unittest.TestCase):
    def test_no_time_without_a_pending_reset(self):
        now = 1800000000.0
        future = datetime.fromtimestamp(now + 3 * 86400, timezone.utc).isoformat()
        with patch.object(statusline_engine.time, "time", return_value=now):
            for value in (
                "1970-01-01T00:00:00Z",
                datetime.fromtimestamp(now - 60, timezone.utc).isoformat(),
                "not a time", 0, -5, None, True,
            ):
                with self.subTest(value=value):
                    self.assertEqual("", statusline_engine._reset_text({"reset_time": value}, "%a"))
            for style in ("%a", "%H:%M"):
                self.assertEqual(
                    time.strftime(style, time.localtime(now + 3 * 86400)),
                    statusline_engine._reset_text({"reset_time": future}, style),
                )

    def test_nothing_on_screen_goes_out_of_date_while_idle(self):
        # agy redraws only when something happens, so an idle screen can be hours old.
        reset_5h = int(time.time()) + 4 * 3600
        reset_7d = int(time.time()) + 3 * 86400
        iso_5h = datetime.fromtimestamp(reset_5h, timezone.utc).isoformat()
        iso_7d = datetime.fromtimestamp(reset_7d, timezone.utc).isoformat()
        for size in statusline_engine.RENDERERS:
            with self.subTest(size=size):
                early, late = (
                    _render(size, {"model": "Gemini Flash", "quota": {
                        "gemini-5h": {"remaining_fraction": 0.5, "reset_time": iso_5h, "reset_in_seconds": left},
                        "gemini-weekly": {"remaining_fraction": 0.5, "reset_time": iso_7d, "reset_in_seconds": left + 3 * 86400},
                    }})[1] for left in (4 * 3600, 3 * 3600)
                )
                self.assertEqual(early, late)
                self.assertNotRegex(early, r"\d\d:\d\d:\d\d")
                if size != "micro":
                    self.assertIn(time.strftime("(%H:%M)", time.localtime(reset_5h)), early)
                    self.assertIn(time.strftime("(%a)", time.localtime(reset_7d)), early)

    def test_weekly_reset_within_24h_shows_weekday_and_clock_time(self):
        now = 1800000000.0
        soon = now + 3 * 3600
        later = now + 2 * 86400
        with patch.object(statusline_engine.time, "time", return_value=now):
            self.assertEqual(
                time.strftime("%a %H:%M", time.localtime(soon)),
                statusline_engine._reset_text({"reset_time": datetime.fromtimestamp(soon, timezone.utc).isoformat()}, "%a"),
            )
            self.assertEqual(
                time.strftime("%a", time.localtime(later)),
                statusline_engine._reset_text({"reset_time": datetime.fromtimestamp(later, timezone.utc).isoformat()}, "%a"),
            )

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


def _busy_payload(cwd, **extra):
    soon = time.time() + 12000
    bucket = {
        "remaining_fraction": 0.05, "reset_in_seconds": 12000,
        "reset_time": datetime.fromtimestamp(soon, timezone.utc).isoformat(),
    }
    return {
        "model": "Gemini 3.8 Flash (High)", "agent_state": "working", "cycle_mode": "accept-edits",
        "artifact_count": 3, "task_count": 2, "cwd": cwd,
        "context_window": {"used_percentage": 93, "total_input_tokens": 400000},
        "quota": {"gemini-5h": dict(bucket), "gemini-weekly": dict(bucket)},
        "banked_resets": {"total_remaining": 2, "claimable_count": 1},
        **extra,
    }


class AutoShrinkTest(unittest.TestCase):
    def test_visible_width_counts_terminal_columns(self):
        for text, width in (
            ("abc", 3), (f"{statusline_engine.BOLD}abc{statusline_engine.RESET}{statusline_engine.CLR}", 3),
            ("🧠", 2), ("⚠️", 2), ("⏱️", 2), ("⚙️2", 3), ("한글", 4), ("█░│…", 4), ("e\u0301", 1),
        ):
            with self.subTest(text=text):
                self.assertEqual(width, statusline_engine.visible_width(text))

    def test_layouts_never_exceed_the_terminal_while_a_smaller_one_fits(self):
        # 72 and 56 columns are where medium and small used to overflow.
        with tempfile.TemporaryDirectory() as directory:
            busy = _busy_payload(directory)
            idle = {k: v for k, v in busy.items() if k not in ("cycle_mode", "banked_resets", "artifact_count", "task_count")}
            for name, payload in (("busy", busy), ("idle", idle)):
                for size in ("large", "medium", "small"):
                    for width in range(62, 140):
                        with self.subTest(payload=name, size=size, width=width):
                            lines = statusline_engine.fit_layout(size, {**payload, "terminal_width": width}).split("\n")
                            self.assertLessEqual(max(map(statusline_engine.visible_width, lines)), width)

    def test_optional_detail_goes_before_the_size_steps_down(self):
        with tempfile.TemporaryDirectory() as directory:
            payload = _busy_payload(directory)
            full = statusline_engine.fit_layout("medium", {**payload, "terminal_width": 200})
            self.assertIn("Artifacts", full)
            narrow = statusline_engine.fit_layout("medium", {**payload, "terminal_width": 90})
            self.assertEqual(3, len(narrow.split("\n")))
            self.assertNotIn("Artifacts", narrow)
            self.assertEqual(1, len(statusline_engine.fit_layout("large", {**payload, "terminal_width": 30}).split("\n")))

    def test_refitting_runs_git_once(self):
        payload = {**_busy_payload("/"), "terminal_width": 30}
        with patch.object(statusline_engine, "get_git_status", wraps=statusline_engine.get_git_status) as git:
            statusline_engine.fit_layout("large", payload)
        self.assertEqual(1, git.call_count)

    def test_terminal_width_from_agy_wins_over_probing(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(
            statusline_engine, "get_terminal_width", return_value=200
        ) as probe:
            payload = _busy_payload(directory)
            self.assertEqual(3, len(statusline_engine.fit_layout("large", {**payload, "terminal_width": 90}).split("\n")))
            probe.assert_not_called()
            for missing in (None, 0, -1, "60", True):
                with self.subTest(width=missing):
                    lines = statusline_engine.fit_layout("large", {**payload, "terminal_width": missing}).split("\n")
                    self.assertEqual(4, len(lines))
            self.assertEqual(5, probe.call_count)

    def test_main_shrinks_to_the_width_agy_sends(self):
        payload = {"model": "Gemini 4 Hydrogen (High)", "cwd": "/", "terminal_width": 60}
        output = io.StringIO()
        with patch.dict(os.environ, {"AGY_STATUSLINE_LIVE_QUOTA": "0"}), patch.object(
            statusline_engine, "get_terminal_width", return_value=200
        ), patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), patch.object(
            sys, "argv", ["statusline_engine.py", "--size", "large"]
        ), redirect_stdout(output):
            os.environ.pop("AGY_STATUSLINE_NO_AUTOSHRINK", None)
            statusline_engine.main()
        plain = re.sub(r"\x1b\[[0-9;]*[mK]", "", output.getvalue())
        self.assertEqual(3, len(plain.splitlines()))
        self.assertIn("🧠 Context", plain)
        self.assertLessEqual(max(map(statusline_engine.visible_width, plain.splitlines())), 60)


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

    def test_expiring_soon_banked_resets_show_warning(self):
        now = 1800000000.0
        exp_soon = now + 6 * 3600
        exp_later = now + 48 * 3600
        exp_hhmm = time.strftime("%H:%M", time.localtime(exp_soon))
        with patch.object(statusline_engine.time, "time", return_value=now):
            usable_soon = {
                "model": "Gemini 4 Hydrogen (High)",
                "banked_resets": {
                    "total_remaining": 2, "claimable_count": 1,
                    "soonest_expire_time": datetime.fromtimestamp(exp_soon, timezone.utc).isoformat(),
                },
            }
            self.assertIn("🎫2⏳", _render("small", usable_soon)[1])
            self.assertIn("🎫 2 resets ⏳", _render("medium", usable_soon)[1])
            self.assertIn(f"🎫 2 resets (1 usable, exp {exp_hhmm})", _render("large", usable_soon)[1])

            held_soon = {
                "model": "Gemini 4 Hydrogen (High)",
                "banked_resets": {
                    "total_remaining": 1, "claimable_count": 0,
                    "soonest_expire_time": datetime.fromtimestamp(exp_soon, timezone.utc).isoformat(),
                },
            }
            yellow = statusline_engine.BOLD + statusline_engine.C_YELLOW
            self.assertIn(f"{yellow}🎫1⏳{statusline_engine.RESET}", _render("small", held_soon)[0])
            self.assertIn(f"🎫 1 reset (exp {exp_hhmm})", _render("large", held_soon)[1])

            later = {
                "model": "Gemini 4 Hydrogen (High)",
                "banked_resets": {
                    "total_remaining": 1, "claimable_count": 0,
                    "soonest_expire_time": datetime.fromtimestamp(exp_later, timezone.utc).isoformat(),
                },
            }
            self.assertNotIn("⏳", _render("small", later)[1])
            self.assertNotIn("exp ", _render("large", later)[1])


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
        self.assertEqual("2026-12-04T04:43:16Z", quota["gemini-5h"]["reset_time"])

    def test_disabled_bucket_overrides_stale_session_and_renders_na(self):
        now = time.time()
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
            "XDG_CACHE_HOME": directory, "AGY_STATUSLINE_LIVE_QUOTA": "1",
        }):
            cache = statusline_engine._quota_cache_path()
            cache.parent.mkdir(parents=True)
            cache.write_text(json.dumps({"ts": now, "quota": {
                "3p-weekly": {"remaining_fraction": 0.0, "reset_time": "2099-12-10T00:00:00Z"},
                "3p-5h": {"disabled": True},
            }}))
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

    def test_unexpected_usage_output_gives_no_quota(self):
        for output in ("", "not json", "[]", "{}", '{"command": null}', '{"command": {"data": {"groups": 5}}}',
                       '{"command": {"data": {"groups": [null]}}}', '{"command": {"data": {"groups": [{"buckets": [{}]}]}}}'):
            with self.subTest(output=output):
                self.assertEqual({}, statusline_engine.parse_usage_json(output))

    def test_refresh_quota_uses_agy_usage_json(self):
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


class UnknownQuotaTest(unittest.TestCase):
    def test_bucket_without_a_known_balance_is_na_not_zero(self):
        # agy 1.5.28+ omits remaining_fraction when the balance is unknown.
        for bucket in ({"reset_in_seconds": 900}, {"remaining_fraction": None}, {"remaining_fraction": "?"}, {}):
            for size in statusline_engine.RENDERERS:
                with self.subTest(bucket=bucket, size=size):
                    plain = _render(size, {"model": "Gemini Flash", "quota": {"gemini-5h": bucket}})[1]
                    five_hour = re.search(r"5H[^│\n]*", plain).group()
                    self.assertIn("N/A", five_hour)
                    self.assertNotIn("0%", five_hour)
                    self.assertNotIn("(", five_hour)


class CustomModelQuotaTest(unittest.TestCase):
    def test_model_outside_every_quota_group_is_na(self):
        quota = {key: {"remaining_fraction": 0.4} for key in ("gemini-5h", "gemini-weekly", "3p-5h", "3p-weekly")}
        for model in ("Gemma 4 31B", "Llama 5", "my-custom-model", None):
            for size in statusline_engine.RENDERERS:
                with self.subTest(model=model, size=size):
                    plain = _render(size, {"model": model, "quota": quota})[1]
                    self.assertEqual(2, plain.count("N/A"))
                    self.assertNotIn("60%", plain)


class ExpiredQuotaTest(unittest.TestCase):
    def test_usage_from_before_a_reset_is_na(self):
        def at(offset):
            return datetime.fromtimestamp(time.time() + offset, timezone.utc).isoformat()

        for reset, remaining, expected in (
            (at(-60), 0.02, "N/A"), (at(-2 * 86400), 0.4, "N/A"), (at(60), 0.02, "98%"),
            # Nothing used before the reset, so probably nothing after it either.
            (at(-60), 1.0, "0%"),
            # Go's and Unix's empty times don't say when the limit resets.
            ("1970-01-01T00:00:00Z", 0.4, "60%"), ("0001-01-01T00:00:00Z", 0.4, "60%"), (None, 0.4, "60%"),
        ):
            bucket = {"remaining_fraction": remaining, "reset_time": reset}
            payload = {"model": "Gemini Flash", "quota": {"gemini-5h": bucket, "gemini-weekly": bucket}}
            for size in statusline_engine.RENDERERS:
                with self.subTest(reset=reset, remaining=remaining, size=size):
                    plain = _render(size, payload)[1]
                    for label in ("5H", "7D"):
                        shown = re.search(label + r"[^│\n]*", plain).group()
                        self.assertIn(expected, shown)
                        self.assertEqual(expected == "98%", "⚠️" in shown)


class PercentageRoundingTest(unittest.TestCase):
    def test_percentages_round_down_without_float_error(self):
        for used in range(101):
            for bucket in (
                {"remaining_fraction": (100 - used) / 100}, {"remaining_fraction": 1 - used / 100},
                {"used_percentage": used}, {"remaining_percentage": 100 - used},
            ):
                with self.subTest(bucket=bucket):
                    self.assertEqual(f"{used}%", statusline_engine._quota_text(bucket))
        for tenths in range(1001):
            with self.subTest(tenths=tenths):
                self.assertEqual(f"{tenths / 10:.1f}%", statusline_engine._pct_text(tenths / 10, 1))
        self.assertEqual("0%", statusline_engine._quota_text({"remaining_fraction": 1.0001}))

    def test_full_and_warning_only_show_once_reached(self):
        for used, whole, tenth, warned in (
            (89.96, "89%", "89.9%", False), (90, "90%", "90.0%", True), (99.96, "99%", "99.9%", True), (100, "100%", "100.0%", True),
        ):
            payload = {
                "model": "Gemini Flash", "context_window": {"used_percentage": used},
                "quota": {key: {"remaining_fraction": 1 - used / 100} for key in ("gemini-5h", "gemini-weekly")},
            }
            for size in statusline_engine.RENDERERS:
                with self.subTest(used=used, size=size):
                    plain = _render(size, payload)[1]
                    shown = re.findall(r"[\d.]+%", plain)
                    self.assertEqual(sorted([tenth if size == "large" else whole, whole, whole]), sorted(shown))
                    self.assertEqual(3 if warned else 0, plain.count("⚠️"))


class CacheAgeTest(unittest.TestCase):
    def _apply(self, age, cached, session, model="Gemini Flash"):
        now = time.time()
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
            "XDG_CACHE_HOME": directory, "AGY_STATUSLINE_LIVE_QUOTA": "1",
        }), patch.object(statusline_engine.subprocess, "Popen"):
            cache = statusline_engine._quota_cache_path()
            cache.parent.mkdir(parents=True)
            cache.write_text(json.dumps({"ts": now - age, "quota": cached}))
            payload = {"model": model, "quota": session}
            statusline_engine.apply_live_quota(payload)
            return tuple(map(statusline_engine._quota_text, statusline_engine.find_quota_buckets(payload)))

    @staticmethod
    def _reading(used, resets_in):
        reset = datetime.fromtimestamp(int(time.time()) + resets_in, timezone.utc).isoformat()
        return {"remaining_fraction": 1 - used / 100, "reset_time": reset}

    def test_limit_that_agy_turned_off_is_na_unless_only_an_old_check_says_so(self):
        off, number = {"disabled": True}, self._reading(95, 3600)
        for age, saved, session, expected in (
            (10, off, number, "N/A"), (590, off, number, "N/A"), (610, off, number, "95%"),
            (10, number, off, "N/A"), (610, number, off, "N/A"),
        ):
            with self.subTest(age=age, session=session):
                self.assertEqual((expected, expected), self._apply(
                    age, {"gemini-weekly": saved, "gemini-5h": saved}, {"gemini-weekly": session, "gemini-5h": session},
                ))

    def test_newer_of_the_session_and_saved_readings_is_shown(self):
        reading, unused = self._reading, {"remaining_fraction": 1.0}
        for session, saved, winner, expected in (
            # Usage only grows until the limit resets, so more used is newer.
            (reading(40, 3600), reading(30, 3600), "session", "40%"),
            (reading(30, 3600), reading(40, 3600), "saved", "40%"),
            (reading(40, 3600), reading(40, 3600), "session", "40%"),
            # Then it starts over with a later reset.
            (reading(3, 18000), reading(95, 3600), "session", "3%"),
            (reading(95, 3600), reading(3, 18000), "saved", "3%"),
            (reading(3, 18000), unused, "session", "3%"),
            # Usage from before the reset loses to anything.
            (reading(95, -60), unused, "saved", "0%"),
            (unused, reading(95, -60), "session", "0%"),
            # A session doesn't always know its quota, for example right after it starts.
            (None, reading(40, 3600), "saved", "40%"),
            ({"reset_in_seconds": 60}, reading(40, 3600), "saved", "40%"),
            (reading(40, 3600), None, "session", "40%"),
        ):
            for age in (10, 590, 610, 172800):
                old = winner == "saved" and age > 600
                with self.subTest(session=session, saved=saved, age=age):
                    self.assertEqual(
                        (expected + (" ⌛" if old else ""),) * 2,
                        self._apply(age, dict.fromkeys(("gemini-weekly", "gemini-5h"), saved),
                                    dict.fromkeys(("gemini-weekly", "gemini-5h"), session)),
                    )

    def test_saved_usage_is_dropped_once_its_limit_has_reset(self):
        passed = datetime.fromtimestamp(time.time() - 40, timezone.utc).isoformat()
        cached = {key: {"remaining_fraction": 0.02, "reset_time": passed} for key in ("gemini-weekly", "gemini-5h")}
        for age in (50, 200, 172800):
            with self.subTest(age=age):
                self.assertEqual(("N/A", "N/A"), self._apply(age, cached, {}))

    def test_old_argon_bucket_does_not_outlive_a_merged_session(self):
        weekly, _ = self._apply(
            172800, {"gemini-argon-wtu-weekly": {"remaining_fraction": 0.1}},
            {"gemini-weekly": {"remaining_fraction": 0.9}}, model="Gemini 4 Argon (High)",
        )
        self.assertEqual("10%", weekly)


class RefreshIntervalTest(unittest.TestCase):
    def test_quota_is_checked_every_five_minutes_and_not_sooner_after_a_failure(self):
        for state, spawned in (
            ({"ts": -290}, 0), ({"ts": -310}, 1),
            ({"ts": -900, "retry_after": 10}, 0), ({"ts": -900, "retry_after": -10}, 1),
        ):
            with self.subTest(state=state), tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
                "XDG_CACHE_HOME": directory, "AGY_STATUSLINE_LIVE_QUOTA": "1",
            }), patch.object(statusline_engine.subprocess, "Popen") as spawn:
                cache = statusline_engine._quota_cache_path()
                cache.parent.mkdir(parents=True)
                cache.write_text(json.dumps({key: time.time() + value for key, value in state.items()}))
                statusline_engine.apply_live_quota({})
                self.assertEqual(spawned, spawn.call_count)

    def test_a_failed_check_waits_as_long_as_a_successful_one(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
            "XDG_CACHE_HOME": directory, "PATH": directory,
        }):
            before = time.time()
            self.assertEqual(1, statusline_engine.refresh_quota())
            state = json.loads(statusline_engine._quota_cache_path().read_text())
            self.assertAlmostEqual(300, state["retry_after"] - before, delta=5)


class RefreshLockTest(unittest.TestCase):
    def test_lock_outlasts_the_longest_refresh(self):
        longest = statusline_engine._USAGE_TIMEOUT
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
            "XDG_CACHE_HOME": directory, "AGY_STATUSLINE_LIVE_QUOTA": "1",
        }), patch.object(statusline_engine.subprocess, "Popen") as spawn:
            lock = statusline_engine._quota_cache_path().with_suffix(".lock")
            lock.parent.mkdir(parents=True)
            for age, spawned in ((longest + 1, 0), (longest + 60, 1)):
                with self.subTest(age=age):
                    lock.touch()
                    then = time.time() - age
                    os.utime(lock, (then, then))
                    statusline_engine.apply_live_quota({})
                    self.assertEqual(spawned, spawn.call_count)


class PendingApprovalTest(unittest.TestCase):
    def test_pending_approval_outranks_the_agent_state_in_every_size(self):
        for state in ("tool_use", "idle", "working"):
            payload = {"model": "Gemini Flash", "agent_state": state, "tool_confirmation_pending": True}
            for size, expected in (
                ("micro", "Gemini Flash ✋ │"), ("small", "Gemini Flash ✋ │"),
                ("medium", "✋ approval"), ("large", "✋ State: APPROVAL"),
            ):
                with self.subTest(state=state, size=size):
                    self.assertIn(expected, _render(size, payload)[1])
                    self.assertNotIn("✋", _render(size, {**payload, "tool_confirmation_pending": False})[1])


class MalformedPayloadTest(unittest.TestCase):
    def test_null_and_mistyped_fields_still_render(self):
        for fields in (
            {"context_window": {"used_percentage": None, "total_input_tokens": None, "context_window_size": None}},
            {"artifact_count": None, "task_count": "3"}, {"vcs": "git"}, {"quota": {"gemini-5h": None}},
        ):
            for size in statusline_engine.RENDERERS:
                with self.subTest(fields=fields, size=size):
                    self.assertIn("Gemini Flash", _render(size, {"model": "Gemini Flash", **fields})[1])


class MissingModelTest(unittest.TestCase):
    def test_no_model_name_is_made_up(self):
        for payload in ({}, {"model": None}, {"model": ""}, {"model": {"id": "", "display_name": ""}}):
            for size in statusline_engine.RENDERERS:
                with self.subTest(payload=payload, size=size), patch.dict(os.environ, {"AGY_MODEL": "Made Up"}):
                    plain = _render(size, dict(payload))[1]
                    self.assertIn("unknown", plain.split("│")[0])


class ClockJumpTest(unittest.TestCase):
    """The system clock going back must not freeze quota until it catches up."""

    def _render_with(self, state, lock_age=None):
        now = time.time()
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
            "XDG_CACHE_HOME": directory, "AGY_STATUSLINE_LIVE_QUOTA": "1",
        }), patch.object(statusline_engine.subprocess, "Popen") as spawn:
            cache = statusline_engine._quota_cache_path()
            cache.parent.mkdir(parents=True)
            cache.write_text(json.dumps({key: now + value for key, value in state.items()} | {
                "quota": {"gemini-5h": {"remaining_fraction": 0.05}},
            }))
            if lock_age is not None:
                lock = cache.with_suffix(".lock")
                lock.touch()
                os.utime(lock, (now - lock_age, now - lock_age))
            payload = {"model": "Gemini Flash", "quota": {"gemini-5h": {"remaining_fraction": 0.9}}}
            statusline_engine.apply_live_quota(payload)
            _, five_hour = statusline_engine.find_quota_buckets(payload)
            return spawn.call_count, statusline_engine._quota_text(five_hour)

    def test_cache_from_the_future_counts_as_too_old(self):
        self.assertEqual((1, "95% ⌛"), self._render_with({"ts": 172800}))
        self.assertEqual((0, "95%"), self._render_with({"ts": -10}))

    def test_retry_delay_from_the_future_is_ignored(self):
        self.assertEqual(1, self._render_with({"ts": -600, "retry_after": 172800})[0])
        self.assertEqual(0, self._render_with({"ts": -600, "retry_after": 30})[0])

    def test_lock_from_the_future_expires(self):
        self.assertEqual(1, self._render_with({"ts": -600}, lock_age=-172800)[0])
        self.assertEqual(0, self._render_with({"ts": -600}, lock_age=-5)[0])


class MicroFitTest(unittest.TestCase):
    def test_micro_shortens_the_model_name_to_fit(self):
        with tempfile.TemporaryDirectory() as directory:
            busy = _busy_payload(directory, tool_confirmation_pending=True)
            for width in range(44, 62):
                with self.subTest(width=width):
                    line = statusline_engine.fit_layout("micro", {**busy, "terminal_width": width})
                    self.assertLessEqual(statusline_engine.visible_width(line), width)
                    self.assertIn("✋", line)
                    self.assertIn("7D", line)
        self.assertIn("Gemini 3.8 Flash ●●●", _render("micro", {"model": "Gemini 3.8 Flash (High)"})[1])
        self.assertIn("Gemini 3.8…\x1b[0m \x1b[2m", statusline_engine.RENDERERS["micro"]({"model": "Gemini 3.8 Flash (High)"}, 1))
        self.assertTrue(statusline_engine.RENDERERS["micro"]({"model": "Gemini 3.8 Flash (High)"}, 2).startswith("🤖 \x1b"))


class PayloadDumpTest(unittest.TestCase):
    def _main(self, payload, env):
        with patch.dict(os.environ, env), patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), patch.object(
            sys, "argv", ["statusline_engine.py", "--size", "micro", "--no-autoshrink"]
        ), redirect_stdout(io.StringIO()) as output:
            statusline_engine.main()
        return output.getvalue()

    def test_dump_is_opt_in_private_and_exact(self):
        payload = {"model": {"display_name": "Gemini Flash"}, "email": "someone@example.invalid", "title": "한글"}
        with tempfile.TemporaryDirectory() as directory:
            env = {"XDG_CACHE_HOME": directory, "AGY_STATUSLINE_LIVE_QUOTA": "0"}
            dump = Path(directory) / "agy-statusline" / "payload.json"
            self._main(payload, {**env, "AGY_STATUSLINE_DUMP": "0"})
            self.assertFalse(dump.exists())
            self.assertIn("Gemini Flash", self._main(payload, {**env, "AGY_STATUSLINE_DUMP": "1"}))
            self.assertEqual(payload, json.loads(dump.read_text()))
            self.assertEqual(0o600, dump.stat().st_mode & 0o777)
            self.assertEqual(["payload.json"], os.listdir(dump.parent))

    def test_failed_dump_still_renders(self):
        with tempfile.TemporaryDirectory() as directory:
            blocker = Path(directory) / "file"
            blocker.write_text("")
            out = self._main({"model": "Gemini Flash"}, {
                "XDG_CACHE_HOME": str(blocker), "AGY_STATUSLINE_LIVE_QUOTA": "0", "AGY_STATUSLINE_DUMP": "1",
            })
            self.assertIn("Gemini Flash", out)


class ResetTimestampParsingTest(unittest.TestCase):
    def test_fractional_seconds_and_zero_times_normalize(self):
        now = 1800000000.0
        with patch.object(statusline_engine.time, "time", return_value=now):
            for stamp in (
                "2027-01-16T08:00:00.5Z",
                "2027-01-16T08:00:00.12345Z",
                "2027-01-16T08:00:00.123456789Z",
                "2027-01-16T08:00:00.123456789z",
                "2027-01-16T17:00:00.1234567+09:00",
            ):
                with self.subTest(stamp=stamp):
                    self.assertGreater(statusline_engine._reset_at({"reset_time": stamp}), now)
                    self.assertNotEqual("", statusline_engine._reset_text({"reset_time": stamp}, "%H:%M"))

            # Go's zero time must normalize to 0.0 just like None/Unix epoch,
            # so an unused bucket without reset_time cannot beat active usage.
            self.assertEqual(0.0, statusline_engine._reset_at({"reset_time": "0001-01-01T00:00:00Z"}))
            payload = {
                "model": "Gemini Flash",
                "quota": {"gemini-5h": {"remaining_fraction": 0.4, "reset_time": "0001-01-01T00:00:00Z"}},
                "_saved_quota": {"gemini-5h": {"remaining_fraction": 1.0}},
            }
            _, five_hour = statusline_engine.find_quota_buckets(payload)
            self.assertEqual("60%", statusline_engine._quota_text(five_hour))


class AccountScopedQuotaCacheTest(unittest.TestCase):
    def test_switching_accounts_ignores_previous_account_cache_and_refreshes_when_due(self):
        now = time.time()
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
            "XDG_CACHE_HOME": directory, "AGY_STATUSLINE_LIVE_QUOTA": "1",
        }), patch.object(statusline_engine.subprocess, "Popen") as spawn:
            acct_a = statusline_engine._account_hash({"email": "alice@example.invalid"})
            cache = statusline_engine._quota_cache_path()
            cache.parent.mkdir(parents=True)
            cache.write_text(json.dumps({
                "ts": now,
                "account": acct_a,
                "quota": {"gemini-5h": {"remaining_fraction": 0.1}},
            }))

            # Same account uses the fresh cache and doesn't respawn.
            payload_a = {"model": "Gemini Helium (High)", "email": "Alice@example.invalid", "quota": {"gemini-5h": {"remaining_fraction": 0.9}}}
            statusline_engine.apply_live_quota(payload_a)
            _, five_h = statusline_engine.find_quota_buckets(payload_a)
            self.assertEqual("90%", statusline_engine._quota_text(five_h))
            spawn.assert_not_called()

            # Different account ignores Account A's quota, but waits its turn: two
            # sessions with different accounts would otherwise refresh nonstop.
            payload_b = {"model": "Gemini Helium (High)", "email": "bob@example.invalid", "quota": {"gemini-5h": {"remaining_fraction": 0.95}}}
            statusline_engine.apply_live_quota(payload_b)
            _, five_h = statusline_engine.find_quota_buckets(payload_b)
            self.assertEqual("5%", statusline_engine._quota_text(five_h))
            spawn.assert_not_called()

            cache.write_text(json.dumps({"ts": now - statusline_engine._REFRESH_EVERY - 1, "account": acct_a, "quota": {}}))
            statusline_engine.apply_live_quota(payload_b)
            spawn.assert_called_once()
            passed_env = spawn.call_args.kwargs["env"]
            self.assertEqual(statusline_engine._account_hash(payload_b), passed_env["AGY_STATUSLINE_ACCOUNT"])

    def test_refresh_does_not_spawn_during_auth_or_init_and_runs_in_temp_dir(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "untrusted"
            project.mkdir()
            for state in ("authenticating", "initializing"):
                with self.subTest(state=state), patch.dict(os.environ, {
                    "XDG_CACHE_HOME": str(root / "cache"), "AGY_STATUSLINE_LIVE_QUOTA": "1",
                }), patch.object(statusline_engine.subprocess, "Popen") as spawn:
                    statusline_engine.apply_live_quota({"agent_state": state})
                    spawn.assert_not_called()

            # refresh_quota must run `agy` in its own clean temp dir and write 0600 cache.
            seen_cwd = root / "cwd.txt"
            agy = root / "agy"
            usage = json.dumps({"command": {"data": {"groups": [
                {"name": "Gemini", "buckets": [{"id": "gemini-5h", "remaining_fraction": 0.8}]},
            ]}}})
            agy.write_text(
                f"#!{sys.executable}\nimport os\n"
                f"open({str(seen_cwd)!r}, 'w').write(os.getcwd())\n"
                f"print({usage!r})\n"
            )
            agy.chmod(0o700)
            env = {
                **os.environ,
                "PATH": str(root) + os.pathsep + os.environ["PATH"],
                "XDG_CACHE_HOME": str(root / "cache2"),
            }
            old_cwd = os.getcwd()
            try:
                os.chdir(project)
                with patch.dict(os.environ, env, clear=True):
                    self.assertEqual(0, statusline_engine.refresh_quota())
                    cache = statusline_engine._quota_cache_path()
                    self.assertEqual(0o600, cache.stat().st_mode & 0o777)
            finally:
                os.chdir(old_cwd)
            self.assertNotEqual(str(project.resolve()), str(Path(seen_cwd.read_text()).resolve()))


class ModelEffortAndHeliumTest(unittest.TestCase):
    def test_helium_and_orchestrator_opus_quota_scoping(self):
        quota = {
            "3p-5h": {"remaining_fraction": 0.7},
            "3p-weekly": {"remaining_fraction": 0.6},
            "gemini-5h": {"remaining_fraction": 0.9},
            "gemini-weekly": {"remaining_fraction": 0.8},
        }
        for model, want_5h, want_7d in (
            ("Gemini Helium (High)", "10%", "20%"),
            ("Helium (XHigh)", "10%", "20%"),
            ("Orchestrator (Opus)", "30%", "40%"),
            ("Orchestrator (Claude Opus 5.5)", "30%", "40%"),
        ):
            with self.subTest(model=model):
                w, f = statusline_engine.find_quota_buckets({"model": model, "quota": quota})
                self.assertEqual(want_5h, statusline_engine._quota_text(f))
                self.assertEqual(want_7d, statusline_engine._quota_text(w))

    def test_effort_field_fallback_and_empty_style_env(self):
        with patch.dict(os.environ, {"AGY_STATUSLINE_EFFORT_STYLE": ""}):
            self.assertEqual(
                "Gemini Neon ●●●",
                statusline_engine.get_model_name({"model": {"display_name": "Gemini Neon", "effort": "high"}}),
            )
            self.assertEqual(
                "Gemini Neon ●●●",
                statusline_engine.get_model_name({"model": {"display_name": "Gemini Neon (High)", "effort": "high"}}),
            )
            self.assertEqual(
                "Orchestrator (Neon)",
                statusline_engine.get_model_name({"model": {"display_name": "Orchestrator (Neon)", "effort": "high"}}),
            )
            self.assertEqual(
                "unknown",
                statusline_engine.get_model_name({"model": {"display_name": "", "effort": "high"}}),
            )
        with patch.dict(os.environ, {"AGY_STATUSLINE_EFFORT_STYLE": "original"}):
            self.assertEqual(
                "Gemini Neon (XHigh)",
                statusline_engine.get_model_name({"model": {"display_name": "Gemini Neon", "effort": "xhigh"}}),
            )


class LayoutDetailAndSanitizationTest(unittest.TestCase):
    def test_large_context_window_size_and_task_count(self):
        plain_unknown = _render("large", {
            "model": "Gemini Neon (High)",
            "task_count": 3,
            "context_window": {"used_percentage": 12.5, "total_input_tokens": 50000, "context_window_size": 0},
        })[1]
        self.assertIn("⚙️ Tasks: 3", plain_unknown)
        self.assertIn("(50.0k tokens)", plain_unknown)
        self.assertNotIn("0k window", plain_unknown)
        self.assertNotIn("1.0M window", plain_unknown)

        for size_val, expected in ((1048576, "1.0M window"), (1000000, "1.0M window"), (200000, "200k window")):
            with self.subTest(size_val=size_val):
                plain = _render("large", {
                    "model": "Gemini Neon (High)",
                    "context_window": {"used_percentage": 10, "context_window_size": size_val},
                })[1]
                self.assertIn(expected, plain)
                self.assertNotIn("Tasks:", plain)

    def test_sanitizes_control_and_escape_sequences_and_clips_cjk_by_width(self):
        evil_payload = {
            "model": "Gemini\x1b]52;c;bad\x07\nFlash\r",
            "cwd": "/tmp/dir\x1b[2J\nline2\x9b2J",
            "vcs": {"type": "git", "branch": "feat\x1b[31m\nbranch"},
        }
        for size in statusline_engine.RENDERERS:
            with self.subTest(size=size):
                raw, plain = _render(size, evil_payload)
                self.assertNotIn("\x1b]52", raw)
                self.assertNotIn("\x1b[2J", raw)
                self.assertNotIn("\r", plain)
                self.assertNotIn("\x9b", raw)  # One-character form of ESC [.
                expected_lines = {"micro": 1, "small": 2, "medium": 3, "large": 4}[size]
                self.assertEqual(expected_lines, len(plain.splitlines()))

        clipped = statusline_engine.format_dir_path("/tmp/프로젝트/아주긴한국어프로젝트이름테스트", max_len=20)
        self.assertLessEqual(statusline_engine.visible_width(clipped), 20)
        self.assertEqual(0, statusline_engine.visible_width("\ufe0f"))
        self.assertEqual(1, statusline_engine.visible_width("a\ufe0e"))

    def test_non_string_cwd_does_not_crash(self):
        for bad_cwd in (123, ["a"], True):
            with self.subTest(cwd=bad_cwd):
                plain = _render("small", {"model": "Gemini Flash", "cwd": bad_cwd, "workspace": {"current_dir": bad_cwd}})[1]
                self.assertIn("Gemini Flash", plain)

    def test_cli_last_flag_wins_and_theme_aliases_work(self):
        output = io.StringIO()
        with patch.dict(os.environ, {"AGY_STATUSLINE_LIVE_QUOTA": "0"}), patch.object(
            sys, "stdin", io.StringIO(json.dumps({"model": "Gemini Flash"}))
        ), patch.object(
            sys, "argv", ["statusline_engine.py", "--size", "large", "--theme", "mocha", "--size", "micro", "--theme", "tn", "--no-autoshrink"]
        ), redirect_stdout(output):
            statusline_engine.main()
        raw = output.getvalue()
        self.assertEqual(1, len(raw.splitlines()))
        # tokyo-night teal is (125, 207, 255)
        self.assertIn("\033[38;2;125;207;255m", raw)
        statusline_engine.apply_theme(statusline_engine.DEFAULT_THEME)


if __name__ == "__main__":
    unittest.main()
