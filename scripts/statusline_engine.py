#!/usr/bin/env python3
"""
Awesome Statusline Engine for Antigravity CLI
==============================================
Supports 4 size levels, 5 color themes, and accurate mode detection
(excluding model names), artifact status & detailed Git indicators:
- micro  (xs)  1 line:  Model + Ctx/5H/7D percentages only
- small  (s)   2 lines: Compact layout (Line 1: Model, State, Mode, Path, Git, Artifacts 📄N ⚙️M)
- medium (m)   3 lines: Balanced layout with Model, State, Mode, Artifacts, Path & Git
- large  (l)   4 lines: Full detailed statusline with Tokens, Artifacts & Quota Bars

Auto-shrinks to a narrower size if the real terminal is too narrow to fit the
configured one (see maybe_shrink()). Run with --selftest to render every
size x theme combination against representative payloads as a regression check.
"""

import os
import sys
import io
import json
import math
import re
import time
import shutil
import subprocess
import tempfile
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Any, Optional, Tuple

RESET = "\033[0m"
BOLD = "\033[1m"
DIM = "\033[2m"
CLR = "\033[K"

# Named roles (teal/pink/peach/...) are a Catppuccin convention; the other
# palettes below are mapped onto the same roles by nearest-fit hue, so some
# roles reuse a color where a theme doesn't have a distinct one (e.g.
# Dracula has no separate blue, Gruvbox's "blue" is teal-leaning). "red" is
# the danger/high-usage endpoint for the Ctx/5H/7D gradient bars.
THEMES: Dict[str, Dict[str, Tuple[int, int, int]]] = {
    "mocha": {
        "teal": (148, 226, 213), "pink": (245, 194, 231), "peach": (250, 179, 135),
        "green": (166, 227, 161), "subtext": (166, 173, 200), "lavender": (180, 190, 254),
        "yellow": (249, 226, 175), "cyan": (137, 220, 235), "blue": (137, 180, 250),
        "red": (210, 15, 57),
    },
    "tokyo-night": {
        "teal": (125, 207, 255), "pink": (187, 154, 247), "peach": (255, 158, 100),
        "green": (158, 206, 106), "subtext": (86, 95, 137), "lavender": (122, 162, 247),
        "yellow": (224, 175, 104), "cyan": (125, 207, 255), "blue": (122, 162, 247),
        "red": (219, 75, 75),
    },
    "nord": {
        "teal": (143, 188, 187), "pink": (180, 142, 173), "peach": (208, 135, 112),
        "green": (163, 190, 140), "subtext": (76, 86, 106), "lavender": (129, 161, 193),
        "yellow": (235, 203, 139), "cyan": (136, 192, 208), "blue": (94, 129, 172),
        "red": (191, 97, 106),
    },
    "dracula": {
        "teal": (139, 233, 253), "pink": (255, 121, 198), "peach": (255, 184, 108),
        "green": (80, 250, 123), "subtext": (98, 114, 164), "lavender": (189, 147, 249),
        "yellow": (241, 250, 140), "cyan": (139, 233, 253), "blue": (189, 147, 249),
        "red": (255, 85, 85),
    },
    "gruvbox": {
        "teal": (142, 192, 124), "pink": (211, 134, 155), "peach": (254, 128, 25),
        "green": (184, 187, 38), "subtext": (146, 131, 116), "lavender": (131, 165, 152),
        "yellow": (250, 189, 47), "cyan": (142, 192, 124), "blue": (131, 165, 152),
        "red": (251, 73, 52),
    },
}
DEFAULT_THEME = "mocha"

# Mocha's gradient bars were hand-tuned with a punchier mid-stop than a
# plain midpoint blend would give (e.g. context ramps toward red faster
# than linear). Preserve that exact curve so the default theme's look
# doesn't regress; other themes derive their mid-stop as a 50% blend
# between their start color and their "red" danger color.
_MOCHA_GRAD_MID = {"ctx": (230, 69, 83), "5h": (30, 102, 245), "7d": (254, 100, 11)}

def _ansi(rgb: Tuple[int, int, int]) -> str:
    return f"\033[38;2;{rgb[0]};{rgb[1]};{rgb[2]}m"

def _lerp(a: Tuple[int, int, int], b: Tuple[int, int, int], t: float) -> Tuple[int, int, int]:
    return (int(a[0] + (b[0] - a[0]) * t), int(a[1] + (b[1] - a[1]) * t), int(a[2] + (b[2] - a[2]) * t))

def _ctx_gradient(start, mid, end):
    def fn(pct: float) -> Tuple[int, int, int]:
        pct = max(0.0, min(100.0, pct))
        if pct < 30:
            return _lerp(start, mid, pct / 30.0)
        if pct < 70:
            return _lerp(mid, end, (pct - 30.0) / 40.0)
        return end
    return fn

def _half_gradient(start, mid, end):
    def fn(pct: float) -> Tuple[int, int, int]:
        pct = max(0.0, min(100.0, pct))
        if pct < 50:
            return _lerp(start, mid, pct / 50.0)
        return _lerp(mid, end, (pct - 50.0) / 50.0)
    return fn

C_TEAL = C_PINK = C_PEACH = C_GREEN = C_SUBTEXT = C_LAVENDER = C_YELLOW = C_CYAN = C_BLUE = C_RED = ""
get_context_color = get_5h_color = get_7d_color = None

def apply_theme(name: str) -> None:
    global C_TEAL, C_PINK, C_PEACH, C_GREEN, C_SUBTEXT, C_LAVENDER, C_YELLOW, C_CYAN, C_BLUE, C_RED
    global get_context_color, get_5h_color, get_7d_color
    theme_key = name if name in THEMES else DEFAULT_THEME
    theme = THEMES[theme_key]
    C_TEAL = _ansi(theme["teal"])
    C_PINK = _ansi(theme["pink"])
    C_PEACH = _ansi(theme["peach"])
    C_GREEN = _ansi(theme["green"])
    C_SUBTEXT = _ansi(theme["subtext"])
    C_LAVENDER = _ansi(theme["lavender"])
    C_YELLOW = _ansi(theme["yellow"])
    C_CYAN = _ansi(theme["cyan"])
    C_BLUE = _ansi(theme["blue"])
    C_RED = _ansi(theme["red"])

    red = theme["red"]
    if theme_key == "mocha":
        ctx_mid, h5_mid, d7_mid = _MOCHA_GRAD_MID["ctx"], _MOCHA_GRAD_MID["5h"], _MOCHA_GRAD_MID["7d"]
    else:
        ctx_mid = _lerp(theme["pink"], red, 0.5)
        h5_mid = _lerp(theme["lavender"], red, 0.5)
        d7_mid = _lerp(theme["yellow"], red, 0.5)
    get_context_color = _ctx_gradient(theme["pink"], ctx_mid, red)
    get_5h_color = _half_gradient(theme["lavender"], h5_mid, red)
    get_7d_color = _half_gradient(theme["yellow"], d7_mid, red)

apply_theme(DEFAULT_THEME)

def mode_color(mode: str) -> str:
    if mode == "plan":
        return BOLD + C_BLUE
    if mode == "accept-edits":
        return BOLD + C_GREEN
    return BOLD + C_PEACH

# Modes the compact layouts leave unmarked: the 🎯 badge flags a mode you
# switched to (plan, accept-edits). agy's default Agent Mode has been "auto"
# since 1.5.7 (older versions sent "" for Default); large still names it.
_QUIET_MODES = {"", "auto", "default"}

def _warn_icon(pct: float, threshold: float = 90.0) -> str:
    return " ⚠️" if pct >= threshold else ""

def generate_bar(pct: float, width: int = 10, bar_type: str = "ctx") -> str:
    fn = get_5h_color if bar_type == "5h" else (get_7d_color if bar_type in ["7d", "weekly"] else get_context_color)
    filled = max(0, min(width, int((pct * width + 50) / 100.0)))
    end_r, end_g, end_b = fn(pct)
    bar = "".join(f"\033[38;2;{fn((i*100.0)/width)[0]};{fn((i*100.0)/width)[1]};{fn((i*100.0)/width)[2]}m█" for i in range(filled))
    bar += "".join(f"\033[38;2;{end_r};{end_g};{end_b}m░" for _ in range(width - filled))
    return f"{bar}{RESET}"

def format_time_remaining(seconds: Optional[int]) -> str:
    if seconds is None or seconds <= 0:
        return ""
    hours = seconds // 3600
    minutes = (seconds % 3600) // 60
    if hours > 0:
        return f"{hours}h{minutes}m"
    return f"{minutes}m"

def format_reset_day(reset_iso_or_seconds: Any) -> str:
    """Local weekday of the next reset, or "" when none is pending.

    agy's /usage gives a quota group you haven't used yet a reset time of the
    Unix epoch (1970-01-01T00:00:00Z). That, like any past or unparseable
    value, means no reset is pending, so it must not render as a weekday.
    """
    now = time.time()
    try:
        if isinstance(reset_iso_or_seconds, str):
            when = datetime.fromisoformat(reset_iso_or_seconds.replace("Z", "+00:00")).timestamp()
        elif isinstance(reset_iso_or_seconds, (int, float)) and not isinstance(reset_iso_or_seconds, bool):
            when = now + reset_iso_or_seconds
        else:
            return ""
        return time.strftime("%a", time.localtime(when)) if when > now else ""
    except (ValueError, OverflowError, OSError):
        return ""

def _quota_active(bucket: Dict[str, Any]) -> bool:
    return bool(bucket) and not bucket.get("disabled")

def _quota_pct(bucket: Dict[str, Any]) -> float:
    if not _quota_active(bucket):
        return 0.0
    if "used_percentage" in bucket:
        return bucket["used_percentage"]
    if "remaining_fraction" in bucket:
        return (1.0 - bucket["remaining_fraction"]) * 100.0
    if "remaining_percentage" in bucket:
        return 100.0 - bucket["remaining_percentage"]
    return 0.0

def _quota_text(bucket: Dict[str, Any]) -> str:
    if not _quota_active(bucket):
        return "N/A"
    return f"{_quota_pct(bucket):.0f}%" + (" ⌛" if bucket.get("_stale") else "")

def _quota_bar(bucket: Dict[str, Any], width: int, kind: str) -> str:
    return generate_bar(_quota_pct(bucket), width, kind) if _quota_active(bucket) else f"{C_SUBTEXT}{'─' * width}{RESET}"

def _banked_resets(data: Dict[str, Any], *, size: str) -> str:
    """agy's banked quota resets: redeeming one refills a quota group to 100%.

    Shown only while you hold one: green once one can be claimed now (agy
    allows that only past a usage threshold), dimmed until then. Counts are
    uses: agy sums each reset's remaining uses into both totals. Kept short
    (expiry lives in /usage) so no layout outgrows its auto-shrink width.
    """
    banked = _safe_dict(data.get("banked_resets"))
    total, usable = (
        n if isinstance(n, int) and not isinstance(n, bool) and n > 0 else 0
        for n in (banked.get("total_remaining"), banked.get("claimable_count"))
    )
    held = max(total, usable)
    if not held:
        return ""
    color = BOLD + C_GREEN if usable else C_SUBTEXT
    if size == "small":
        return f"{color}🎫{held}{RESET}"
    text = f"{color}🎫 {held} reset{'s' if held != 1 else ''}{RESET}"
    return text + (f" ({usable} usable)" if usable and size == "large" else "")

def find_quota_buckets(data: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Finds the weekly and five-hour quota buckets for the active model's group.

    Antigravity CLI splits quota per model family rather than one global
    bucket (confirmed via `/usage`, which shows separate "GEMINI MODELS" and
    "CLAUDE AND GPT MODELS" groups, each with its own Weekly and Five Hour
    limit). Exact JSON key spelling for these buckets isn't documented, so
    they're matched by keyword instead of a fixed key name, and scoped to
    whichever group the active model belongs to when more than one matches.
    """
    quota = data.get("quota") or data.get("rate_limits") or {}
    if not isinstance(quota, dict):
        return {}, {}

    model_obj = data.get("model")
    model_name = ""
    if isinstance(model_obj, dict):
        model_name = f"{model_obj.get('display_name') or ''} {model_obj.get('id') or ''}".lower()
    elif isinstance(model_obj, str):
        model_name = model_obj.lower()

    # Pro's Argon bucket is weekly only when present; once merged into Gemini
    # Models (or on Ultra), Argon uses the shared Gemini buckets.
    group_hints: List[str] = []
    if any(name in model_name for name in ("claude", "gpt")):
        group_hints = ["3p", "claude", "gpt"]
    elif "argon" in model_name:
        has_argon = any("argon" in key.lower() for key in quota)
        group_hints = ["argon"] if has_argon and "ultra" not in str(data.get("plan_tier", "")).lower() else ["gemini"]
    elif any(name in model_name for name in ("gemini", "orchestrator", "neon", "carbon", "hydrogen", "flash")):
        group_hints = ["gemini"]

    def pick(keywords: List[str]) -> Dict[str, Any]:
        matches = [
            (k, v) for k, v in quota.items()
            if isinstance(v, dict) and any(kw in k.lower().replace("_", "-") for kw in keywords)
        ]
        if not matches:
            return {}
        for hint in group_hints:
            for k, v in matches:
                name = k.lower()
                if hint in name and not (hint == "gemini" and "argon" in name):
                    return v
        if group_hints:
            return {}
        return matches[0][1]

    weekly = pick(["week", "7d"])
    five_hour = pick(["five-hour", "fivehour", "5h", "5-hour"])
    return weekly, five_hour

def _quota_cache_path() -> Path:
    base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return base / "agy-statusline" / "quota_cli.json"

def _read_quota_cache() -> Dict[str, Any]:
    try:
        state = json.loads(_quota_cache_path().read_text())
        if not isinstance(state, dict):
            return {}
        for key in ("ts", "retry_after"):
            value = state.get(key, 0)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                return {}
        return state
    except (OSError, ValueError):
        return {}

def _usage_family(group: str) -> str:
    group = group.lower()
    if "argon" in group:
        return "gemini-argon-wtu"
    if "gemini" in group:
        return "gemini"
    if "claude" in group or "gpt" in group:
        return "3p"
    return ""

def _usage_window(label: str) -> str:
    label = label.lower()
    if "week" in label or "7d" in label:
        return "weekly"
    if "five hour" in label or "5h" in label:
        return "5h"
    return ""

def _attach_reset_time(bucket: Dict[str, Any], reset_str: Any) -> None:
    if not isinstance(reset_str, str) or not reset_str.strip():
        return
    clean = reset_str.strip()
    try:
        reset = datetime.fromisoformat(clean.replace("Z", "+00:00"))
        bucket["reset_time"] = clean
        bucket["reset_in_seconds"] = max(0, int(reset.timestamp() - time.time()))
    except (ValueError, OverflowError, OSError):
        pass

def parse_usage_quota(output: str) -> Dict[str, Any]:
    """Normalize the TSV returned by `agy -p /usage`, without model calls."""
    quota = {}
    for line in output.splitlines():
        fields = line.split("\t")
        if len(fields) < 3:
            continue
        group, label, percentage = fields[:3]
        family, window = _usage_family(group), _usage_window(label)
        if not family or not window:
            continue
        pct_str = percentage.strip()
        if pct_str.lower() == "disabled":
            quota[f"{family}-{window}"] = {"disabled": True}
            continue
        if not pct_str.endswith("%"):
            continue
        try:
            remaining = float(pct_str[:-1]) / 100
        except ValueError:
            continue
        if not 0 <= remaining <= 1:
            continue
        bucket: Dict[str, Any] = {"remaining_fraction": remaining}
        if len(fields) > 3:
            _attach_reset_time(bucket, fields[3])
        quota[f"{family}-{window}"] = bucket
    return quota

def parse_usage_json(output: str) -> Dict[str, Any]:
    """Normalize the JSON returned by `agy usage --json` (agy 1.5.22+)."""
    try:
        payload = json.loads(output)
    except ValueError:
        return {}
    if not isinstance(payload, dict):
        return {}
    groups = _safe_dict(_safe_dict(payload.get("command")).get("data")).get("groups")
    quota: Dict[str, Any] = {}
    if isinstance(groups, list):
        for group in groups:
            if not isinstance(group, dict):
                continue
            group_name = str(group.get("name") or "")
            buckets = group.get("buckets")
            if not isinstance(buckets, list):
                continue
            for raw in buckets:
                if not isinstance(raw, dict):
                    continue
                key = str(raw.get("id") or "").strip()
                if not key:
                    family = _usage_family(group_name)
                    window = _usage_window(str(raw.get("window") or raw.get("name") or ""))
                    key = f"{family}-{window}" if family and window else ""
                if not key:
                    continue
                if raw.get("disabled") is True:
                    quota[key] = {"disabled": True}
                    continue
                remaining = raw.get("remaining_fraction")
                if isinstance(remaining, bool) or not isinstance(remaining, (int, float)) or not 0 <= remaining <= 1:
                    continue
                bucket: Dict[str, Any] = {"remaining_fraction": float(remaining)}
                _attach_reset_time(bucket, raw.get("reset_time"))
                quota[key] = bucket
    if quota:
        return quota
    response_text = payload.get("response")
    return parse_usage_quota(response_text) if isinstance(response_text, str) else {}

def refresh_quota() -> int:
    """Refresh outside the render process, using the CLI's own account/backend."""
    path = _quota_cache_path()
    state = _read_quota_cache()
    result = 1
    try:
        with tempfile.TemporaryDirectory(prefix="agy-statusline-") as directory:
            log_file = str(Path(directory) / "usage.log")
            env = {**os.environ, "AGY_STATUSLINE_LIVE_QUOTA": "0"}
            quota: Dict[str, Any] = {}
            try:
                response = subprocess.run(
                    ["agy", "--log-file", log_file, "usage", "--json"],
                    capture_output=True, text=True, check=True, timeout=15, env=env,
                )
                quota = parse_usage_json(response.stdout)
            except subprocess.SubprocessError:
                pass
            if not quota:
                response = subprocess.run(
                    ["agy", "--log-file", log_file, "-p", "/usage", "--print-timeout", "15s"],
                    capture_output=True, text=True, check=True, timeout=20, env=env,
                )
                quota = parse_usage_quota(response.stdout)
        if not quota:
            raise ValueError("no quota rows in /usage output")
        state = {"quota": quota, "ts": time.time()}
        result = 0
    except (OSError, ValueError, subprocess.SubprocessError):
        state["retry_after"] = time.time() + 60
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(f".{os.getpid()}.tmp")
        temp.write_text(json.dumps(state))
        temp.replace(path)
    except OSError:
        result = 1
    finally:
        path.with_suffix(".lock").unlink(missing_ok=True)
    return result

def apply_live_quota(data: Dict[str, Any]) -> None:
    """Draw the cache immediately and refresh it in the background every minute."""
    if os.environ.get("AGY_STATUSLINE_LIVE_QUOTA", "1").strip().lower() in {"0", "false", "no", "off"}:
        return
    state = _read_quota_cache()
    now = time.time()
    age = now - state.get("ts", 0)
    cached = state.get("quota")
    if isinstance(cached, dict) and cached:
        quota = _safe_dict(data.get("quota") or data.get("rate_limits"))
        live = {}
        for key, bucket in cached.items():
            if not isinstance(bucket, dict):
                continue
            live[key] = {**bucket, "_stale": age > 120}
            reset_time = bucket.get("reset_time")
            if isinstance(reset_time, str):
                try:
                    reset = datetime.fromisoformat(reset_time.replace("Z", "+00:00"))
                    live[key]["reset_in_seconds"] = max(0, int(reset.timestamp() - now))
                except (ValueError, OverflowError, OSError):
                    pass
        # Cached aliases must precede session keys because selection uses order.
        has_live_argon = any("argon" in k.lower() for k in live)
        data["quota"] = {
            **live,
            **{
                key: bucket for key, bucket in quota.items()
                if key not in live and (has_live_argon or "argon" not in key.lower())
            },
        }
    if age < 60 or now < state.get("retry_after", 0):
        return
    lock = _quota_cache_path().with_suffix(".lock")
    try:
        lock.parent.mkdir(parents=True, exist_ok=True)
        if lock.exists() and now - lock.stat().st_mtime > 30:
            lock.unlink(missing_ok=True)
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
    except OSError:
        return
    try:
        subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "--refresh-quota"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True,
        )
    except OSError:
        lock.unlink(missing_ok=True)

def read_stdin_json() -> Dict[str, Any]:
    if not sys.stdin.isatty():
        try:
            raw = sys.stdin.read()
            if raw and raw.strip():
                data = json.loads(raw)
                # main() reads fields before its render guard; a non-object
                # payload must not crash the prompt line there.
                return data if isinstance(data, dict) else {}
        except Exception:
            pass
    return {}

def _safe_dict(v: Any) -> Dict[str, Any]:
    """Antigravity's payload schema is undocumented and can shift between
    versions — guard against a field being missing, null, or a bare string
    where a dict is expected, so the statusline degrades instead of crashing.
    """
    return v if isinstance(v, dict) else {}

def get_model_name(data: Dict[str, Any]) -> str:
    model_obj = data.get("model")
    model_name = os.environ.get("AGY_MODEL", "Gemini 3.6 Flash (High)")
    if isinstance(model_obj, dict):
        model_name = model_obj.get("display_name") or model_obj.get("id") or model_name
    elif isinstance(model_obj, str) and model_obj.strip():
        model_name = model_obj
    effort_labels = {
        "dots": {"low": "●○○", "medium": "●●○", "high": "●●●", "xhigh": "●●●+", "max": "●●●⚡"},
        "bars": {"low": "▰▱▱", "medium": "▰▰▱", "high": "▰▰▰", "xhigh": "▰▰▰+", "max": "▰▰▰⚡"},
        "minimal": {"low": "L", "medium": "M", "high": "H", "xhigh": "XH", "max": "MAX"},
    }.get(os.environ.get("AGY_STATUSLINE_EFFORT_STYLE", "dots").strip().lower())
    if effort_labels:
        model_name = re.sub(
            r"\s*\((low|medium|high|xhigh|max)\)\s*$",
            lambda match: " " + effort_labels[match.group(1).lower()], model_name, flags=re.IGNORECASE,
        )
    return model_name

def _is_orchestrator(data: Dict[str, Any]) -> bool:
    model_obj = data.get("model")
    if isinstance(model_obj, dict):
        text = f"{model_obj.get('display_name') or ''} {model_obj.get('id') or ''}"
    elif isinstance(model_obj, str):
        text = model_obj
    else:
        text = os.environ.get("AGY_MODEL", "")
    return "orchestrator" in text.lower()

def _model_icon(data: Dict[str, Any]) -> str:
    return "🎼" if _is_orchestrator(data) else "🤖"

def _format_model_name(data: Dict[str, Any], *, size: str) -> str:
    name = get_model_name(data)
    if not _is_orchestrator(data):
        return name
    match = re.match(r"^orchestrator(?:\s*\((.+)\))?$", name.strip(), flags=re.IGNORECASE)
    if not match:
        return name
    planner = (match.group(1) or "").strip()
    if size == "micro":
        return f"Orch ({planner})" if planner else "Orch"
    if size in ("small", "medium"):
        return f"Orchestrator · {planner}" if planner else "Orchestrator"
    return name

def format_dir_path(cwd: str, max_len: Optional[int] = None) -> str:
    home = os.path.expanduser("~")
    dir_path = "~" if cwd == home else (f"~{cwd[len(home):]}" if cwd.startswith(home + "/") else cwd)
    if max_len and len(dir_path) > max_len:
        parts = [p for p in dir_path.split("/") if p]
        tail = "/".join(parts[-2:]) if len(parts) >= 2 else dir_path
        dir_path = f"…/{tail}"
    return dir_path

def resolve_execution_mode(data: Dict[str, Any]) -> str:
    """Resolves the active permission/cycle mode (plan, accept-edits, bypass, default).

    Antigravity CLI exposes this as top-level "cycle_mode" (confirmed via
    manager.go SetCycleMode / statusline_debug capture: values seen are
    "auto" (the default Agent Mode since agy 1.5.7), "plan", "accept-edits",
    and "" for the older Default mode). "execution_mode" is a
    separate, unrelated field (reasoning speed: planning/fast) and is only
    used as a last-resort fallback below for older CLI versions.
    """
    cycle_mode = data.get("cycle_mode")
    if isinstance(cycle_mode, str) and cycle_mode.strip():
        return cycle_mode.strip().lower()

    model_obj = data.get("model")
    model_name = ""
    if isinstance(model_obj, dict):
        model_name = (model_obj.get("display_name") or model_obj.get("id") or "").lower()
    elif isinstance(model_obj, str):
        model_name = model_obj.lower()

    keys_to_check = [
        "prompt_mode", "mode", "current_mode",
        "agent_mode", "planner_mode", "output_style", "execution_mode"
    ]
    # "planning"/"fast" are confirmed execution_mode (reasoning-speed) values,
    # not permission-mode values — never let them surface as if they were
    # the cycle/permission mode, even via this last-resort fallback.
    reasoning_speed_values = {"planning", "fast"}
    for k in keys_to_check:
        val = data.get(k)
        if isinstance(val, dict):
            val = val.get("name") or val.get("id") or val.get("mode")
        if val and isinstance(val, str) and val.strip():
            res = val.strip().lower()
            # Ignore defaults, model names, and model keywords
            if res not in ["default", "normal", "standard", "none"]:
                if k == "execution_mode" and res in reasoning_speed_values:
                    continue
                if model_name and res in model_name:
                    continue
                if any(kw in res for kw in ["gemini", "claude", "gpt", "flash", "pro"]):
                    continue
                return res

    # Fallback: check active conversation brain directory for recent plan artifacts
    conv_id = data.get("conversation_id") or data.get("session_id")
    transcript_path = data.get("transcript_path", "")
    
    brain_dir = None
    if transcript_path:
        try:
            brain_dir = Path(transcript_path).parent.parent
        except Exception:
            pass
    elif conv_id:
        brain_dir = Path.home() / ".gemini" / "antigravity-cli" / "brain" / str(conv_id)

    if brain_dir and brain_dir.exists():
        try:
            plan_files = list(brain_dir.glob("*plan*.md"))
            now = time.time()
            for p in plan_files:
                if (now - p.stat().st_mtime) < 1800:
                    return "planning"
        except Exception:
            pass

    return ""

def format_git_sync(counts: Dict[str, int]) -> str:
    return "".join(f" {C_CYAN}{arrow}{counts[key]}{RESET}" for key, arrow in (("ahead", "↑"), ("behind", "↓")) if counts.get(key))

# A statusline polls git on every render. Without this, `git status` takes
# .git/index.lock to opportunistically refresh the index, which races with the
# user's own git commands ("Unable to create index.lock: File exists").
GIT_ENV = {**os.environ, "GIT_OPTIONAL_LOCKS": "0"}

def _parse_git_branch(header: str) -> str:
    if not header.startswith("## "):
        return "HEAD"
    summary = header[3:].strip()
    if summary.startswith("HEAD ("):
        return "HEAD"
    for prefix in ("No commits yet on ", "Initial commit on "):
        if summary.startswith(prefix):
            summary = summary[len(prefix):]
            break
    return summary.split("...", 1)[0].strip() or "HEAD"

def get_git_status(cwd: str, vcs_payload: Optional[Dict[str, Any]] = None) -> Tuple[str, str, Dict[str, int], str]:
    """Returns (branch, git_disp, counts, mod_disp).

    mod_disp is the dirty/clean indicator (📝 symbols or ✅) split out on its
    own so callers can place it at the end of the line instead of stuck
    right after the branch name.
    """
    branch = (vcs_payload.get("branch") if vcs_payload else None)
    try:
        # Single git call with timeout: this runs on every prompt render, so
        # avoiding extra git invocations keeps redraws fast and non-blocking.
        status_proc = subprocess.run(
            ["git", "-C", cwd, "status", "--porcelain", "--branch", "--ahead-behind"],
            capture_output=True, text=True, check=False, timeout=2, env=GIT_ENV
        )
        if status_proc.returncode != 0:
            return "", "", {"staged": 0, "unstaged": 0, "untracked": 0, "conflicted": 0}, ""

        status_raw = status_proc.stdout

        # NOTE: don't .strip() status_raw as a whole — porcelain status codes
        # are fixed two-char columns where a leading space is meaningful
        # (e.g. " M" = unstaged-only); stripping the full string eats that
        # space off the first line and misclassifies it as staged.
        status_lines = [l for l in status_raw.splitlines() if l.strip()]
        header = status_lines.pop(0) if status_lines and status_lines[0].startswith("## ") else ""
        if not branch:
            branch = _parse_git_branch(header)
        ahead = re.search(r"\bahead (\d+)", header)
        behind = re.search(r"\bbehind (\d+)", header)

        # Unmerged (conflicted) entries use XY codes like "UU", "AA", "DD",
        # "AU", "UA", "UD", "DU" — neither X nor Y alone reliably means
        # "conflicted" (e.g. plain "A" is just staged-add), so they're
        # matched as a fixed set of codes rather than folded into the
        # staged/unstaged checks below, which would otherwise silently drop
        # them (X="U"/Y="U" isn't in "MADRC" or "MD") and render mid-conflict
        # repos as "Clean".
        conflict_codes = {"UU", "AA", "DD", "AU", "UA", "UD", "DU"}
        conflicted = sum(1 for l in status_lines if l[:2] in conflict_codes)
        staged = sum(1 for l in status_lines if l[:2] not in conflict_codes and l[0] in "MADRC")
        unstaged = sum(1 for l in status_lines if l[:2] not in conflict_codes and l[1] in "MD")
        untracked = sum(1 for l in status_lines if l.startswith("??"))

        counts = {
            "staged": staged, "unstaged": unstaged, "untracked": untracked, "conflicted": conflicted,
            "ahead": int(ahead.group(1)) if ahead else 0,
            "behind": int(behind.group(1)) if behind else 0,
        }

        if not status_lines:
            mod_disp = f"{C_GREEN}✅{RESET}"
        else:
            symbols = ""
            if conflicted > 0: symbols += f"{C_RED}✗{RESET}"
            if staged > 0: symbols += f"{C_GREEN}+{RESET}"
            if unstaged > 0: symbols += f"{C_YELLOW}!{RESET}"
            if untracked > 0: symbols += f"{C_SUBTEXT}?{RESET}"
            mod_disp = f"📝{symbols}"

        git_disp = f"{C_GREEN}🌿({branch}){RESET}{format_git_sync(counts)}{mod_disp}"

        return branch, git_disp, counts, mod_disp
    except Exception:
        if branch:
            dirty = vcs_payload.get("dirty", False) if vcs_payload else False
            mod_disp = f"{C_YELLOW}📝{RESET}" if dirty else f"{C_GREEN}✅{RESET}"
            return branch, f"{C_GREEN}🌿({branch}){RESET}{mod_disp}", {"staged": 0, "unstaged": 0, "untracked": 0, "conflicted": 0}, mod_disp
        return "", "", {"staged": 0, "unstaged": 0, "untracked": 0, "conflicted": 0}, ""

_AGENT_STATES = {
    "thinking": ("🤔", "thinking"),
    "working": ("✨", "working"),
    "tool_use": ("🔧", "working"),
    "reviewing": ("👀", "reviewing"),
    "initializing": ("⏳", "init"),
    "authenticating": ("🔑", "auth"),
    "error": ("❌", "error"),
}

def _agent_state_info(data: Dict[str, Any]) -> Optional[Tuple[str, str, str]]:
    state = str(data.get("agent_state") or "").lower()
    entry = _AGENT_STATES.get(state)
    if not entry:
        return None
    glyph, label = entry
    colors = {
        "thinking": C_PINK,
        "working": C_CYAN,
        "tool_use": C_PEACH,
        "reviewing": C_LAVENDER,
        "initializing": C_YELLOW,
        "authenticating": C_YELLOW,
        "error": C_RED,
    }
    return glyph, colors.get(state, C_CYAN), label

def _pipe() -> str:
    return f"{DIM}{C_SUBTEXT}│{RESET}"

def _format_agent_state(data: Dict[str, Any], *, include_label: bool) -> str:
    info = _agent_state_info(data)
    if not info:
        return ""
    glyph, color, label = info
    suffix = f" {label}" if include_label else ""
    return f" {color}{glyph}{suffix}{RESET}"

def render_small(data: Dict[str, Any]):
    model_name = _format_model_name(data, size="small")
    state_str = _format_agent_state(data, include_label=False)
    model_disp = f"{_model_icon(data)} {BOLD}{C_TEAL}{model_name}{RESET}{state_str}"

    exec_mode = resolve_execution_mode(data)
    mode_disp = f"{mode_color(exec_mode)}🎯 {exec_mode.upper()}{RESET}" if exec_mode not in _QUIET_MODES else ""

    cwd = _safe_dict(data.get("workspace")).get("current_dir") or data.get("cwd") or os.getcwd()
    dir_path = format_dir_path(cwd, max_len=40)
    dir_disp = f"📂 {C_SUBTEXT}{dir_path}{RESET}"

    _, git_disp, _, dirty_disp = get_git_status(cwd, data.get("vcs"))
    branch_disp = git_disp[:-len(dirty_disp)] if git_disp and dirty_disp and git_disp.endswith(dirty_disp) else git_disp

    artifacts = data.get("artifact_count", 0)
    tasks = data.get("task_count", 0)
    art_parts = []
    if artifacts > 0:
        art_parts.append(f"{C_LAVENDER}📄{artifacts}{RESET}")
    if tasks > 0:
        art_parts.append(f"{C_PEACH}⚙️{tasks}{RESET}")

    art_disp = (" " + " ".join(art_parts)) if art_parts else ""
    git_part = f" {branch_disp}" if branch_disp else ""
    dirty_part = f" {dirty_disp}" if dirty_disp else ""
    mode_part = f" {mode_disp}" if mode_disp else ""

    sep = _pipe()
    line1 = f"{model_disp} {sep} {dir_disp}{git_part}{art_disp}{dirty_part}{mode_part}"

    ctx_pct = _safe_dict(data.get("context_window")).get("used_percentage", 0.0)
    cr, cg, cb = get_context_color(ctx_pct)
    ctx_disp = f"🧠 {C_PINK}Ctx{RESET} {generate_bar(ctx_pct, 10, 'ctx')} {BOLD}\033[38;2;{cr};{cg};{cb}m{ctx_pct:.0f}%{RESET}{_warn_icon(ctx_pct)}"

    w_data, f_data = find_quota_buckets(data)

    f_pct = _quota_pct(f_data) if f_data else 0.0
    f_reset = format_time_remaining(f_data.get("reset_in_seconds")) if _quota_active(f_data) and f_data.get("reset_in_seconds") else ""
    fr, fg, fb = get_5h_color(f_pct)
    f_disp = f"{C_LAVENDER}5H{RESET} {_quota_bar(f_data, 10, '5h')} {BOLD}\033[38;2;{fr};{fg};{fb}m{_quota_text(f_data)}{RESET}{_warn_icon(f_pct)}" + (f" ({f_reset})" if f_reset else "")

    w_pct = _quota_pct(w_data) if w_data else 0.0
    w_reset = format_reset_day(w_data.get("reset_time") or w_data.get("reset_in_seconds")) if _quota_active(w_data) else ""
    wr, wg, wb = get_7d_color(w_pct)
    w_disp = f"{C_YELLOW}7D{RESET} {_quota_bar(w_data, 10, '7d')} {BOLD}\033[38;2;{wr};{wg};{wb}m{_quota_text(w_data)}{RESET}{_warn_icon(w_pct)}" + (f" ({w_reset})" if w_reset else "")

    banked = _banked_resets(data, size="small")
    line2 = f" {sep} ".join(filter(None, [ctx_disp, f_disp, w_disp, banked, f"{C_SUBTEXT}🕒 {time.strftime('%H:%M:%S')}{RESET}"]))
    print(f"{line1}{CLR}\n{line2}{CLR}")

def render_medium(data: Dict[str, Any]):
    sep = _pipe()
    model_name = _format_model_name(data, size="medium")
    state_str = _format_agent_state(data, include_label=True)
    model_disp = f"{_model_icon(data)} {BOLD}{C_TEAL}{model_name}{RESET}{state_str}"

    exec_mode = resolve_execution_mode(data)
    mode_disp = f" {sep} 🎯 {mode_color(exec_mode)}{exec_mode.upper()}{RESET}" if exec_mode not in _QUIET_MODES else ""

    tasks = data.get("task_count", 0)
    artifacts = data.get("artifact_count", 0)
    task_parts = []
    if artifacts > 0:
        task_parts.append(f"{C_LAVENDER}📄 Artifacts {artifacts}{RESET}")
    if tasks > 0:
        task_parts.append(f"{C_PEACH}⚙️ Tasks {tasks}{RESET}")
    task_disp = (f" {sep} " + f" {sep} ".join(task_parts)) if task_parts else f" {sep} {C_SUBTEXT}📄 Artifacts 0{RESET}"

    line1 = f"{model_disp}{task_disp}{mode_disp}"

    cwd = _safe_dict(data.get("workspace")).get("current_dir") or data.get("cwd") or os.getcwd()
    dir_path = format_dir_path(cwd, max_len=48)
    dir_disp = f"📂 {C_SUBTEXT}{dir_path}{RESET}"

    _, git_disp, _, _ = get_git_status(cwd, data.get("vcs"))

    line2 = f"{dir_disp} {git_disp}"

    ctx_pct = _safe_dict(data.get("context_window")).get("used_percentage", 0.0)
    cr, cg, cb = get_context_color(ctx_pct)
    ctx_disp = f"🧠 {C_PINK}Context{RESET} {generate_bar(ctx_pct, 10, 'ctx')} {BOLD}\033[38;2;{cr};{cg};{cb}m{ctx_pct:.0f}%{RESET}{_warn_icon(ctx_pct)}"

    w_data, f_data = find_quota_buckets(data)

    f_pct = _quota_pct(f_data) if f_data else 0.0
    f_reset = format_time_remaining(f_data.get("reset_in_seconds")) if _quota_active(f_data) and f_data.get("reset_in_seconds") else ""
    fr, fg, fb = get_5h_color(f_pct)
    f_disp = f"{C_LAVENDER}5H{RESET} {_quota_bar(f_data, 10, '5h')} {BOLD}\033[38;2;{fr};{fg};{fb}m{_quota_text(f_data)}{RESET}{_warn_icon(f_pct)}" + (f" ({f_reset})" if f_reset else "")

    w_pct = _quota_pct(w_data) if w_data else 0.0
    w_reset = format_reset_day(w_data.get("reset_time") or w_data.get("reset_in_seconds")) if _quota_active(w_data) else ""
    wr, wg, wb = get_7d_color(w_pct)
    w_disp = f"{C_YELLOW}7D{RESET} {_quota_bar(w_data, 10, '7d')} {BOLD}\033[38;2;{wr};{wg};{wb}m{_quota_text(w_data)}{RESET}{_warn_icon(w_pct)}" + (f" ({w_reset})" if w_reset else "")

    banked = _banked_resets(data, size="medium")
    line3 = f" {sep} ".join(filter(None, [ctx_disp, f_disp, w_disp, banked, f"{C_SUBTEXT}🕒 {time.strftime('%H:%M:%S')}{RESET}"]))
    print(f"{line1}{CLR}\n{line2}{CLR}\n{line3}{CLR}")

def render_large(data: Dict[str, Any]):
    sep = _pipe()
    model_name = _format_model_name(data, size="large")
    model_disp = f"{_model_icon(data)} Model: {BOLD}{C_TEAL}{model_name}{RESET}"

    info = _agent_state_info(data)
    if info:
        state_icon, _, label = info
        state_label = label.upper()
    else:
        state_icon, state_label = "💤", "IDLE"
    state_disp = f"{state_icon} State: {C_PINK}{state_label}{RESET}"

    exec_mode = resolve_execution_mode(data)
    mode_str = exec_mode.upper() if exec_mode else "DEFAULT"
    mode_disp = f"🎯 Mode: {mode_color(exec_mode)}{mode_str}{RESET}"

    artifacts = data.get("artifact_count", 0)
    art_disp = f" {sep} 📄 Artifacts: {C_LAVENDER}{artifacts}{RESET}"

    line1 = f"{model_disp} {sep} {state_disp}{art_disp} {sep} {mode_disp}"

    cwd = _safe_dict(data.get("workspace")).get("current_dir") or data.get("cwd") or os.getcwd()
    dir_path = format_dir_path(cwd)
    dir_disp = f"📂 Workspace: {C_SUBTEXT}{dir_path}{RESET}"

    branch, _, counts, _ = get_git_status(cwd, data.get("vcs"))
    if branch:
        branch_disp = f"{C_GREEN}{branch}{RESET}{format_git_sync(counts)}"
        staged, unstaged, untracked = counts["staged"], counts["unstaged"], counts["untracked"]
        conflicted = counts.get("conflicted", 0)
        if staged == 0 and unstaged == 0 and untracked == 0 and conflicted == 0:
            git_disp = f"🌿 Git: {branch_disp} {C_GREEN}✅ Clean{RESET}"
        else:
            conflict_part = f", conflicted: {C_RED}{conflicted}{RESET}" if conflicted else ""
            status_label = f"{C_RED}⚠️ Conflict{RESET}" if conflicted else f"{C_YELLOW}📝 Modified{RESET}"
            git_disp = (
                f"🌿 Git: {branch_disp} "
                f"(staged: {C_GREEN}{staged}{RESET}, unstaged: {C_YELLOW}{unstaged}{RESET}, untracked: {C_SUBTEXT}{untracked}{RESET}{conflict_part}) "
                f"{status_label}"
            )
    else:
        git_disp = ""

    line2 = f"{dir_disp} {sep} {git_disp}" if git_disp else dir_disp

    ctx = _safe_dict(data.get("context_window"))
    ctx_pct = ctx.get("used_percentage", 0.0)
    cr, cg, cb = get_context_color(ctx_pct)

    total_in = ctx.get("total_input_tokens", 0)
    total_out = ctx.get("total_output_tokens", 0)
    used_tok = total_in + total_out
    ctx_size = ctx.get("context_window_size", 1048576)
    used_k = f"{used_tok/1000.0:.1f}k" if used_tok > 0 else "0k"
    size_m = f"{ctx_size/1048576.0:.1f}M" if ctx_size >= 1048576 else f"{ctx_size/1000.0:.0f}k"

    ctx_bar = generate_bar(ctx_pct, 20, "ctx")
    line3 = f"🧠 Context Window: {BOLD}\033[38;2;{cr};{cg};{cb}m{ctx_pct:.1f}%{RESET}{_warn_icon(ctx_pct)} [{ctx_bar}] ({used_k} / {size_m} tokens)"
    # The quota line already fills large's 100-column budget; this one has room.
    banked = _banked_resets(data, size="large")
    if banked:
        line3 += f" {sep} {banked}"

    w_data, f_data = find_quota_buckets(data)

    f_pct = _quota_pct(f_data) if f_data else 0.0
    f_reset = format_time_remaining(f_data.get("reset_in_seconds")) if _quota_active(f_data) and f_data.get("reset_in_seconds") else ""
    fr, fg, fb = get_5h_color(f_pct)
    f_disp = f"⏱️ 5H Quota: {BOLD}\033[38;2;{fr};{fg};{fb}m{_quota_text(f_data)}{RESET}{_warn_icon(f_pct)} [{_quota_bar(f_data, 12, '5h')}]" + (f" ({f_reset})" if f_reset else "")

    w_pct = _quota_pct(w_data) if w_data else 0.0
    w_reset = format_reset_day(w_data.get("reset_time") or w_data.get("reset_in_seconds")) if _quota_active(w_data) else ""
    wr, wg, wb = get_7d_color(w_pct)
    w_disp = f"📅 7D Quota: {BOLD}\033[38;2;{wr};{wg};{wb}m{_quota_text(w_data)}{RESET}{_warn_icon(w_pct)} [{_quota_bar(w_data, 12, '7d')}]" + (f" ({w_reset})" if w_reset else "")

    line4 = f" {sep} ".join([f_disp, w_disp, f"{C_SUBTEXT}🕒 {time.strftime('%H:%M:%S')}{RESET}"])
    print(f"{line1}{CLR}\n{line2}{CLR}\n{line3}{CLR}\n{line4}{CLR}")

def render_micro(data: Dict[str, Any]):
    """1-line, no-bars layout for very cramped panes (tmux/screen status
    bars, split panes): model name plus Ctx/5H/7D percentages only."""
    sep = _pipe()
    model_name = _format_model_name(data, size="micro")
    model_disp = f"{_model_icon(data)} {BOLD}{C_TEAL}{model_name}{RESET}"

    ctx_pct = _safe_dict(data.get("context_window")).get("used_percentage", 0.0)
    cr, cg, cb = get_context_color(ctx_pct)
    ctx_disp = f"{C_PINK}Ctx{RESET} {BOLD}\033[38;2;{cr};{cg};{cb}m{ctx_pct:.0f}%{RESET}{_warn_icon(ctx_pct)}"

    w_data, f_data = find_quota_buckets(data)

    f_pct = _quota_pct(f_data) if f_data else 0.0
    fr, fg, fb = get_5h_color(f_pct)
    f_disp = f"{C_LAVENDER}5H{RESET} {BOLD}\033[38;2;{fr};{fg};{fb}m{_quota_text(f_data)}{RESET}{_warn_icon(f_pct)}"

    w_pct = _quota_pct(w_data) if w_data else 0.0
    wr, wg, wb = get_7d_color(w_pct)
    w_disp = f"{C_YELLOW}7D{RESET} {BOLD}\033[38;2;{wr};{wg};{wb}m{_quota_text(w_data)}{RESET}{_warn_icon(w_pct)}"

    line1 = f" {sep} ".join([model_disp, ctx_disp, f_disp, w_disp])
    print(f"{line1}{CLR}")

RENDERERS = {
    "small": render_small,
    "medium": render_medium,
    "large": render_large,
    "micro": render_micro,
}
_SIZE_ALIASES = {"s": "small", "m": "medium", "l": "large", "xs": "micro"}

def canonical_size(size: str) -> str:
    size = _SIZE_ALIASES.get(size, size)
    return size if size in RENDERERS else "large"

_SHRINK_ORDER = ["large", "medium", "small", "micro"]
_SIZE_MIN_WIDTH = {"large": 100, "medium": 72, "small": 56, "micro": 0}

def get_terminal_width(default: int = 200) -> int:
    """Best-effort real terminal width, even though stdout is piped/captured
    here (Antigravity runs this as a subprocess and reads its stdout) —
    /dev/tty refers to the controlling terminal regardless of stdio
    redirection. Falls back to a generous default when it can't be
    determined at all, so non-interactive/test usage is unaffected.
    """
    try:
        with open("/dev/tty") as tty:
            return os.get_terminal_size(tty.fileno()).columns
    except Exception:
        pass
    try:
        return shutil.get_terminal_size(fallback=(default, 24)).columns
    except Exception:
        return default

def maybe_shrink(size: str, width: Any = None) -> str:
    """Auto-downgrade to a narrower layout if the terminal can't fit the
    configured one, so a wide layout doesn't wrap/break in a narrow pane.
    `width` is the payload's "terminal_width", the real width agy reports;
    older versions don't send it, so the terminal is probed instead.
    Thresholds are a rough heuristic (not an exact rendered-width
    measurement), tuned to each layout's roughly-fixed-width content.
    """
    if isinstance(width, bool) or not isinstance(width, int) or width <= 0:
        width = get_terminal_width()
    idx = _SHRINK_ORDER.index(size)
    for candidate in _SHRINK_ORDER[idx:]:
        if width >= _SIZE_MIN_WIDTH[candidate]:
            return candidate
    return "micro"

# Quota block copied verbatim from an agy 1.1.25 statusline payload, so the
# selftest exercises the real key spelling and the real value encoding
# (remaining_fraction, not used_percentage) rather than an invented shape.
_LIVE_QUOTA = {
    "3p-5h": {"remaining_fraction": 1, "reset_time": "2026-09-04T04:13:30Z", "reset_in_seconds": 13639},
    "3p-weekly": {"remaining_fraction": 1, "reset_time": "2026-09-10T23:13:30Z", "reset_in_seconds": 600439},
    "gemini-5h": {"remaining_fraction": 0.9045697, "reset_time": "2026-09-04T03:45:44Z", "reset_in_seconds": 11973},
    "gemini-weekly": {"remaining_fraction": 0.9840949, "reset_time": "2026-09-10T22:45:44Z", "reset_in_seconds": 598773},
}

def _test_bucket_scoping() -> bool:
    """The active model must select its own group's buckets, not whichever
    happens to be first in the payload. agy emits the 3p-* pair first, so a
    broken group hint still looks correct for Claude/GPT and only shows up
    as a wrong number on Gemini — check both directions.
    """
    cases = [
        ("Gemini 3.8 Flash (High)", "gemini-weekly", "gemini-5h"),
        ("Gemini 4 Hydrogen (XHigh)", "gemini-weekly", "gemini-5h"),
        ("Gemini 4 Neon (High)", "gemini-weekly", "gemini-5h"),
        ("Gemini 4 Carbon (Medium)", "gemini-weekly", "gemini-5h"),
        ("Gemini 4 Argon (Medium)", "gemini-weekly", "gemini-5h"),
        ("Orchestrator (Neon)", "gemini-weekly", "gemini-5h"),
        ("Orchestrator (Carbon)", "gemini-weekly", "gemini-5h"),
        ("Orchestrator (Argon)", "gemini-weekly", "gemini-5h"),
        ("Claude Sonnet 4.5", "3p-weekly", "3p-5h"),
        ("GPT-5.1 (Medium)", "3p-weekly", "3p-5h"),
    ]
    ok = True
    for model, want_w, want_f in cases:
        weekly, five_hour = find_quota_buckets(
            {"model": {"display_name": model}, "quota": _LIVE_QUOTA}
        )
        if weekly is not _LIVE_QUOTA[want_w] or five_hour is not _LIVE_QUOTA[want_f]:
            ok = False
            print(
                f"FAIL bucket scoping for {model!r}: got ({weekly!r}, {five_hour!r}), "
                f"want ({want_w!r}, {want_f!r})",
                file=sys.stderr,
            )
    return ok

def selftest() -> bool:
    sample_payloads = [
        {},
        {
            "model": {"display_name": "Gemini 3.8 Flash (High)"}, "cycle_mode": "plan", "agent_state": "working",
            "artifact_count": 2, "task_count": 1,
            "context_window": {"used_percentage": 92},
            "quota": _LIVE_QUOTA,
            "banked_resets": {"total_remaining": 2, "claimable_count": 1, "soonest_expire_time": "2026-12-10T00:00:00Z"},
        },
        {"model": "bare-string-model", "agent_state": "thinking"},
    ]
    ok = _test_bucket_scoping()
    for size in RENDERERS:
        for theme in THEMES:
            apply_theme(theme)
            for payload in sample_payloads:
                try:
                    with redirect_stdout(io.StringIO()):
                        RENDERERS[size](payload)
                except Exception as e:
                    ok = False
                    print(f"FAIL size={size} theme={theme} payload_keys={list(payload.keys())}: {e!r}", file=sys.stderr)
    apply_theme(DEFAULT_THEME)
    combos = len(RENDERERS) * len(THEMES) * len(sample_payloads)
    if ok:
        print(f"selftest OK — bucket scoping + {combos} combinations rendered without error")
    else:
        print("selftest FAILED — see stderr for details", file=sys.stderr)
    return ok

def main():
    if "--refresh-quota" in sys.argv:
        sys.exit(refresh_quota())
    size = "large"
    if "--size" in sys.argv:
        idx = sys.argv.index("--size")
        if idx + 1 < len(sys.argv):
            size = sys.argv[idx + 1].lower()

    theme = os.environ.get("AGY_STATUSLINE_THEME", DEFAULT_THEME)
    if "--theme" in sys.argv:
        idx = sys.argv.index("--theme")
        if idx + 1 < len(sys.argv):
            theme = sys.argv[idx + 1].lower()
    apply_theme(theme.replace(" ", "-").replace("_", "-"))

    if "--selftest" in sys.argv:
        sys.exit(0 if selftest() else 1)

    size = canonical_size(size)
    data = read_stdin_json()
    if "--no-autoshrink" not in sys.argv and os.environ.get("AGY_STATUSLINE_NO_AUTOSHRINK") != "1":
        size = maybe_shrink(size, data.get("terminal_width"))
    apply_live_quota(data)

    try:
        RENDERERS[size](data)
    except Exception:
        # Antigravity's payload schema is undocumented and can change without
        # notice — never let a render bug take down the whole prompt line.
        print(f"🤖 agy{CLR}")

if __name__ == "__main__":
    main()
