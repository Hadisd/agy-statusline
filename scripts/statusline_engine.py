#!/usr/bin/env python3
"""
Awesome Statusline Engine for Antigravity CLI
==============================================
Supports 4 size levels, 5 color themes, the permission mode, artifact status
& detailed Git indicators:
- micro  (xs)  1 line:  Model + Ctx/5H/7D percentages only
- small  (s)   2 lines: Compact layout (Line 1: Model, State, Mode, Path, Git, Artifacts 📄N ⚙️M)
- medium (m)   3 lines: Balanced layout with Model, State, Mode, Artifacts, Path & Git
- large  (l)   4 lines: Full detailed statusline with Tokens, Artifacts & Quota Bars

Drops optional detail, then steps down a size, when the rendered layout is wider
than the terminal (see fit_layout()). Run with --selftest to render every
size x theme combination against representative payloads as a regression check.
"""

import hashlib
import os
import sys
import json
import math
import re
import time
import shutil
import subprocess
import tempfile
import unicodedata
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
_THEME_ALIASES = {
    "catppuccin": "mocha",
    "catppuccin-mocha": "mocha",
    "tokyonight": "tokyo-night",
    "tn": "tokyo-night",
    "gruvbox-dark": "gruvbox",
}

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
    norm = name.strip().lower().replace(" ", "-").replace("_", "-")
    norm = _THEME_ALIASES.get(norm, norm)
    theme_key = norm if norm in THEMES else DEFAULT_THEME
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
# switched to (plan, accept-edits). "auto" is agy's default since 1.5.7. "" is
# the mode that asks before acting, which agy calls "request review"; it was
# "default" before 1.6.2. large names every mode.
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

def _num(value: Any, default: Any = 0) -> Any:
    """`value` if it is a finite number, else `default` (null, string, bool...)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return default
    return value

def _pct_text(pct: float, digits: int = 0) -> str:
    """Rounded down, so 100% means used up and 90% always comes with its ⚠️.

    The inner round() undoes float error first: 10% used can arrive as
    9.999999999999998.
    """
    scale = 10 ** digits
    return f"{math.floor(round(max(0.0, pct) * scale, 6)) / scale:.{digits}f}%"

_FRAC_SECONDS_RE = re.compile(r"\.(\d+)(?=[+-]\d{2}:\d{2}|[Zz]|$)")

def _parse_iso_time(raw: Any) -> float:
    """Parse an RFC3339 timestamp to Unix seconds, or 0.0 when missing/epoch.

    Fractional seconds are normalized to 6 digits so Python 3.9/3.10 accept
    Go's RFC3339Nano timestamps.
    """
    if not isinstance(raw, str):
        return 0.0
    try:
        text = raw.strip()
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        text = _FRAC_SECONDS_RE.sub(lambda m: "." + m.group(1)[:6].ljust(6, "0"), text)
        ts = datetime.fromisoformat(text).timestamp()
        return ts if ts > 0 else 0.0
    except (AttributeError, ValueError, OverflowError, OSError):
        return 0.0

def _reset_at(bucket: Dict[str, Any]) -> float:
    """Unix time of the bucket's reset, or 0 when agy gives none.

    0 is also what agy sends for a limit you haven't used yet (1970-01-01 or
    Go's 0001-01-01).
    """
    return _parse_iso_time(bucket.get("reset_time")) if isinstance(bucket, dict) else 0.0

def _reset_text(bucket: Dict[str, Any], style: str) -> str:
    """Local time of the bucket's next reset, or "" when none is pending.

    When `style` is "%a" (weekly limit) and the reset is less than 24 hours
    away, includes "%H:%M" (e.g. "Sun 08:54") so an imminent or tomorrow-morning
    reset is unambiguous. A countdown would be wrong most of the time: agy
    doesn't redraw while idle.
    """
    when = _reset_at(bucket)
    now = time.time()
    if when <= now:
        return ""
    if style == "%a" and when - now < 86400:
        style = "%a %H:%M"
    return time.strftime(style, time.localtime(when))

def _quota_used(bucket: Dict[str, Any]) -> Optional[float]:
    """Used percentage, or None when agy doesn't say.

    Since 1.5.28 agy omits the remaining fields when a bucket's balance is
    unknown, so a missing value must not be read as "nothing used". Usage from
    before a reset that has passed since doesn't count anymore either.
    """
    if not bucket or bucket.get("disabled"):
        return None
    for key, to_used in (
        ("used_percentage", lambda v: v),
        ("remaining_fraction", lambda v: (1.0 - v) * 100.0),
        ("remaining_percentage", lambda v: 100.0 - v),
    ):
        value = _num(bucket.get(key), None)
        if value is not None:
            used = round(to_used(value), 6)
            return None if used > 0 and 0 < _reset_at(bucket) <= time.time() else used
    return None

def _recency(bucket: Dict[str, Any]) -> Tuple[bool, bool, float, float]:
    """Sorts readings of one limit from oldest to newest by what they say.

    They carry no timestamp, but usage only grows until the limit resets: a
    later reset is newer, then more usage. A reading without a usable number
    counts as the oldest, and one that says agy turned the limit off as the
    newest, unless it was saved long ago.
    """
    used = _quota_used(bucket)
    turned_off = bucket.get("disabled") is True and not bucket.get("_stale")
    return turned_off, used is not None, _reset_at(bucket), used or 0.0

def _quota_text(bucket: Dict[str, Any]) -> str:
    used = _quota_used(bucket)
    if used is None:
        return "N/A"
    return _pct_text(used) + (" ⌛" if bucket.get("_stale") else "")

def _banked_resets(data: Dict[str, Any], *, size: str) -> str:
    """agy's banked quota resets: redeeming one refills a quota group to 100%.

    Shown only while you hold one: green once one can be claimed now (agy
    allows that only past a usage threshold), dimmed until then. Flags resets
    expiring within 24 hours with ⏳ (and local expiry time in large). Counts
    are uses: agy sums each reset's remaining uses into both totals.
    """
    banked = _safe_dict(data.get("banked_resets"))
    total, usable = (
        n if isinstance(n, int) and not isinstance(n, bool) and n > 0 else 0
        for n in (banked.get("total_remaining"), banked.get("claimable_count"))
    )
    held = max(total, usable)
    if not held:
        return ""
    expire_at = _parse_iso_time(banked.get("soonest_expire_time"))
    now = time.time()
    expiring_soon = now < expire_at <= now + 86400
    color = BOLD + C_GREEN if usable else (BOLD + C_YELLOW if expiring_soon else C_SUBTEXT)
    if size == "small":
        return f"{color}🎫{held}{'⏳' if expiring_soon else ''}{RESET}"
    if size == "medium":
        return f"{color}🎫 {held} reset{'s' if held != 1 else ''}{' ⏳' if expiring_soon else ''}{RESET}"
    text = f"{color}🎫 {held} reset{'s' if held != 1 else ''}{RESET}"
    details = []
    if usable:
        details.append(f"{usable} usable")
    if expiring_soon:
        details.append(f"exp {time.strftime('%H:%M', time.localtime(expire_at))}")
    return text + (f" ({', '.join(details)})" if details else "")

def find_quota_buckets(data: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Finds the weekly and five-hour quota buckets for the active model's group.

    Antigravity CLI splits quota per model family rather than one global
    bucket (confirmed via `/usage`, which shows separate "GEMINI MODELS" and
    "CLAUDE AND GPT MODELS" groups, each with its own Weekly and Five Hour
    limit). Exact JSON key spelling for these buckets isn't documented, so
    they're matched by keyword instead of a fixed key name, and scoped to the
    group the active model belongs to. A model outside every group, such as a
    custom one, gets no bucket. The newer of the session's own reading and the
    saved one wins (see apply_live_quota).
    """
    sources = [
        source for source in (data.get("quota"), data.get("_saved_quota"))
        if source and isinstance(source, dict)
    ]
    model_name = _model_text(data)

    # Pro's Argon bucket is weekly only when present; once merged into Gemini
    # Models (or on Ultra), Argon uses the shared Gemini buckets. An outdated
    # reading may still have the old one, so it takes both to believe it.
    group_hints: List[str] = []
    if any(name in model_name for name in ("claude", "gpt")) or (
        "orchestrator" in model_name and any(name in model_name for name in ("opus", "sonnet"))
    ):
        group_hints = ["3p", "claude", "gpt"]
    elif "argon" in model_name:
        has_argon = all(any("argon" in key.lower() for key in source) for source in sources)
        group_hints = ["argon"] if has_argon and "ultra" not in str(data.get("plan_tier", "")).lower() else ["gemini"]
    elif any(name in model_name for name in ("gemini", "orchestrator", "neon", "carbon", "helium", "hydrogen", "flash")):
        group_hints = ["gemini"]

    def pick(keywords: List[str]) -> Dict[str, Any]:
        return max((
            bucket for source in sources for key, bucket in source.items()
            if isinstance(bucket, dict)
            and any(keyword in key.lower().replace("_", "-") for keyword in keywords)
            and any(hint in key.lower() for hint in group_hints)
            and ("argon" in key.lower()) == ("argon" in group_hints)
        ), key=_recency, default={})

    weekly = pick(["week", "7d"])
    five_hour = pick(["five-hour", "fivehour", "5h", "5-hour"])
    return weekly, five_hour

# Each refresh costs seconds of CPU time and starts every MCP server you have
# configured, so it is only a backup: agy keeps an active session's quota fresh.
_REFRESH_EVERY = 300
_STALE_AFTER = 2 * _REFRESH_EVERY
_USAGE_TIMEOUT = 20
# Must outlast a refresh that runs into its timeout, or a second one starts
# alongside it.
_REFRESH_LOCK_EXPIRY = _USAGE_TIMEOUT + 10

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

def parse_usage_json(output: str) -> Dict[str, Any]:
    """The limits in `agy usage --json`, in the form the payload's quota has."""
    try:
        return {
            bucket["id"]: {key: bucket[key] for key in ("remaining_fraction", "reset_time", "disabled") if key in bucket}
            for group in json.loads(output)["command"]["data"]["groups"]
            for bucket in group.get("buckets") or ()
        }
    except (ValueError, LookupError, TypeError, AttributeError):
        return {}

def _account_hash(data: Dict[str, Any]) -> str:
    email = data.get("email")
    if isinstance(email, str) and email.strip():
        return hashlib.sha256(email.strip().lower().encode()).hexdigest()[:16]
    return ""

def _write_json_private(path: Path, payload: Dict[str, Any], *, indent: Optional[int] = None) -> None:
    temp = path.with_suffix(f".{os.getpid()}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as file:
            json.dump(payload, file, indent=indent, ensure_ascii=indent is None)
        temp.replace(path)
    except OSError:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        raise

def refresh_quota() -> int:
    """Refresh outside the render process, using the CLI's own account/backend."""
    path = _quota_cache_path()
    state = _read_quota_cache()
    account = os.environ.get("AGY_STATUSLINE_ACCOUNT", "").strip()
    result = 1
    try:
        with tempfile.TemporaryDirectory(prefix="agy-statusline-") as directory:
            response = subprocess.run(
                ["agy", "--log-file", str(Path(directory) / "usage.log"), "usage", "--json"],
                cwd=directory, capture_output=True, text=True, check=True, timeout=_USAGE_TIMEOUT,
                env={**os.environ, "AGY_STATUSLINE_LIVE_QUOTA": "0"},
            )
        quota = parse_usage_json(response.stdout)
        if not quota:
            raise ValueError("no limits in the output of agy usage")
        state = {"quota": quota, "ts": time.time()}
        if account:
            state["account"] = account
        result = 0
    except (OSError, ValueError, subprocess.SubprocessError):
        state["retry_after"] = time.time() + _REFRESH_EVERY
    try:
        _write_json_private(path, state)
    except OSError:
        result = 1
    finally:
        path.with_suffix(".lock").unlink(missing_ok=True)
    return result

def apply_live_quota(data: Dict[str, Any]) -> None:
    """Add the saved quota to `data`, and refresh it in the background when due.

    All sessions share it: one that sat idle keeps sending its old numbers.
    """
    if os.environ.get("AGY_STATUSLINE_LIVE_QUOTA", "1").strip().lower() in {"0", "false", "no", "off"}:
        return
    state = _read_quota_cache()
    now = time.time()
    account = _account_hash(data)
    saved_account = state.get("account") if isinstance(state.get("account"), str) else ""
    same_account = not (account and saved_account and account != saved_account)
    age = now - state.get("ts", 0)
    if age < 0:
        # Written "in the future": the clock has gone back since. Its real age
        # is unknown, so treat it as too old rather than as fresh for days.
        age = math.inf
    if same_account:
        data["_saved_quota"] = {
            key: {**bucket, "_stale": age > _STALE_AFTER}
            for key, bucket in _safe_dict(state.get("quota")).items() if isinstance(bucket, dict)
        }
    # This also applies to another account's numbers: sessions with different
    # accounts replace each other's, and would refresh nonstop. A retry_after
    # further off than one interval also means the clock went back.
    if age < _REFRESH_EVERY or now < state.get("retry_after", 0) <= now + _REFRESH_EVERY:
        return
    if data.get("agent_state") in ("authenticating", "initializing"):
        return
    lock = _quota_cache_path().with_suffix(".lock")
    try:
        lock.parent.mkdir(parents=True, exist_ok=True)
        if lock.exists() and abs(now - lock.stat().st_mtime) > _REFRESH_LOCK_EXPIRY:
            lock.unlink(missing_ok=True)
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
    except OSError:
        return
    try:
        subprocess.Popen(
            # As in the wrappers. -I: don't load modules from the project folder.
            # -X utf8: agy speaks UTF-8 in any locale.
            [sys.executable, "-I", "-X", "utf8", str(Path(__file__).resolve()), "--refresh-quota"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True,
            env={**os.environ, "AGY_STATUSLINE_ACCOUNT": account},
        )
    except OSError:
        lock.unlink(missing_ok=True)

def save_payload(data: Dict[str, Any]) -> None:
    """Keep the latest payload for debugging (AGY_STATUSLINE_DUMP=1). Readable
    only by you: it includes your email address and conversation title."""
    try:
        _write_json_private(_quota_cache_path().with_name("payload.json"), data, indent=2)
    except OSError:
        pass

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

def _model_text(data: Dict[str, Any]) -> str:
    """The model's name and id in lower case, to look for keywords in."""
    model = data.get("model")
    if isinstance(model, dict):
        model = f"{model.get('display_name') or ''} {model.get('id') or ''}"
    return model.lower() if isinstance(model, str) else ""

_ESCAPE_RE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])")
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")

def _sanitize(text: str) -> str:
    """Strip terminal escape sequences and control characters from external text."""
    return _CTRL_RE.sub("", _ESCAPE_RE.sub("", text))

_EFFORT_STYLES = {
    "dots": {"low": "●○○", "medium": "●●○", "high": "●●●", "xhigh": "●●●+", "max": "●●●⚡"},
    "bars": {"low": "▰▱▱", "medium": "▰▰▱", "high": "▰▰▰", "xhigh": "▰▰▰+", "max": "▰▰▰⚡"},
    "minimal": {"low": "L", "medium": "M", "high": "H", "xhigh": "XH", "max": "MAX"},
}
_EFFORT_ORIGINAL = {"low": "(Low)", "medium": "(Medium)", "high": "(High)", "xhigh": "(XHigh)", "max": "(Max)"}

def get_model_name(data: Dict[str, Any]) -> str:
    model = data.get("model")
    effort_field = ""
    if isinstance(model, dict):
        raw_effort = model.get("effort")
        if isinstance(raw_effort, str):
            effort_field = raw_effort.strip().lower()
        model = model.get("display_name") or model.get("id")
    cleaned = _sanitize(model).strip() if isinstance(model, str) else ""
    model_name = cleaned or "unknown"
    style = (os.environ.get("AGY_STATUSLINE_EFFORT_STYLE") or "dots").strip().lower()
    effort_labels = _EFFORT_STYLES.get(style)
    if re.search(r"\s*\((low|medium|high|xhigh|max)\)\s*$", model_name, flags=re.IGNORECASE):
        if effort_labels:
            model_name = re.sub(
                r"\s*\((low|medium|high|xhigh|max)\)\s*$",
                lambda match: " " + effort_labels[match.group(1).lower()], model_name, flags=re.IGNORECASE,
            )
    elif cleaned and effort_field in _EFFORT_ORIGINAL and not _is_orchestrator(data):
        label = effort_labels[effort_field] if effort_labels else _EFFORT_ORIGINAL[effort_field]
        model_name = f"{model_name} {label}"
    return model_name

def _is_orchestrator(data: Dict[str, Any]) -> bool:
    return "orchestrator" in _model_text(data)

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

def _clip(text: str, max_len: int) -> str:
    if max_len <= 0 or visible_width(text) <= max_len:
        return text
    if max_len == 1:
        return "…"
    out: List[str] = []
    width = 0
    previous = 0
    budget = max_len - 1
    for char in text:
        if char == "\ufe0f":
            if previous == 1:
                if width + 1 > budget:
                    break
                width += 1
                previous = 2
            out.append(char)
            continue
        if unicodedata.combining(char) or unicodedata.category(char) in ("Mn", "Me", "Cf"):
            out.append(char)
            continue
        cw = 2 if unicodedata.east_asian_width(char) in "WF" else 1
        if width + cw > budget:
            break
        out.append(char)
        width += cw
        previous = cw
    return "".join(out).rstrip() + "…"

def format_dir_path(cwd: str, max_len: Optional[int] = None) -> str:
    cwd = _sanitize(cwd)
    home = _sanitize(os.path.expanduser("~"))
    dir_path = "~" if cwd == home else (f"~{cwd[len(home):]}" if cwd.startswith(home + "/") else cwd)
    if max_len and visible_width(dir_path) > max_len:
        parts = [p for p in dir_path.split("/") if p]
        if parts:
            dir_path = f"…/{'/'.join(parts[-2:])}"
            if visible_width(dir_path) > max_len:
                dir_path = f"…/{_clip(parts[-1], max_len - 2)}"
    return dir_path

def resolve_execution_mode(data: Dict[str, Any]) -> str:
    """agy's permission mode in lower case; "" is request review."""
    mode = data.get("cycle_mode")
    return _sanitize(mode).strip().lower() if isinstance(mode, str) else ""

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

# agy stops the statusline after 5 seconds, and turns it off if that keeps happening.
_GIT_TIMEOUT = 2

_NO_GIT_COUNTS = {"staged": 0, "unstaged": 0, "untracked": 0, "conflicted": 0}

def _run_git(cwd: str, *args: str, timeout: float) -> "subprocess.CompletedProcess[str]":
    # The -c options stop commands planted in a folder's files: a monitor named
    # in its git config, and a bare repo hidden in a normal clone.
    return subprocess.run(
        ["git", "-C", cwd, "-c", "core.fsmonitor=false", "-c", "safe.bareRepository=explicit", *args],
        capture_output=True, encoding="utf-8", errors="replace", check=False, timeout=timeout, env=GIT_ENV,
    )

def get_git_status(cwd: str) -> Tuple[str, Dict[str, int], str]:
    """Returns (branch, counts, mod_disp); branch is "" outside a repo.

    mod_disp is the dirty/clean indicator (📝 symbols or ✅), separate so
    callers can place it at the end of the line. It is "" when git needs too
    long to tell.
    """
    try:
        # Single git call with timeout: this runs on every prompt render, so
        # avoiding extra git invocations keeps redraws fast and non-blocking.
        try:
            status_proc = _run_git(cwd, "status", "--porcelain", "--branch", "--ahead-behind", timeout=_GIT_TIMEOUT)
        except subprocess.TimeoutExpired:
            # Too many files to scan in time, but the branch name is quick to read.
            head = _run_git(cwd, "branch", "--show-current", timeout=1)
            return head.stdout.strip() or ("" if head.returncode else "HEAD"), dict(_NO_GIT_COUNTS), ""
        if status_proc.returncode != 0:
            return "", dict(_NO_GIT_COUNTS), ""

        status_raw = status_proc.stdout

        # NOTE: don't .strip() status_raw as a whole — porcelain status codes
        # are fixed two-char columns where a leading space is meaningful
        # (e.g. " M" = unstaged-only); stripping the full string eats that
        # space off the first line and misclassifies it as staged. And not
        # .splitlines(), which also splits at Unicode line breaks in file names.
        status_lines = [l for l in status_raw.split("\n") if l.strip()]
        header = status_lines.pop(0) if status_lines and status_lines[0].startswith("## ") else ""
        branch = _parse_git_branch(header)
        ahead = re.search(r"\bahead (\d+)", header)
        behind = re.search(r"\bbehind (\d+)", header)

        # Unmerged (conflicted) entries use XY codes like "UU", "AA", "DD",
        # "AU", "UA", "UD", "DU" — neither X nor Y alone reliably means
        # "conflicted" (e.g. plain "A" is just staged-add), so they're
        # matched as a fixed set of codes rather than folded into the
        # staged/unstaged checks below, which would otherwise silently drop
        # them (X="U"/Y="U" isn't in change_codes) and render mid-conflict
        # repos as "Clean". The second column takes the same codes as the
        # first: "T" is a type change, " A" comes from `git add -N`.
        conflict_codes = {"UU", "AA", "DD", "AU", "UA", "UD", "DU"}
        change_codes = "MTADRC"
        conflicted = sum(1 for l in status_lines if l[:2] in conflict_codes)
        staged = sum(1 for l in status_lines if l[:2] not in conflict_codes and l[0] in change_codes)
        unstaged = sum(1 for l in status_lines if l[:2] not in conflict_codes and l[1] in change_codes)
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

        return branch, counts, mod_disp
    except Exception:
        return "", dict(_NO_GIT_COUNTS), ""

_AGENT_STATES = {
    "working": ("✨", "working"),
    "tool_use": ("🔧", "working"),
    "reviewing": ("👀", "reviewing"),
    "initializing": ("⏳", "init"),
    "authenticating": ("🔑", "auth"),
    "error": ("❌", "error"),
}

def _agent_state_info(data: Dict[str, Any]) -> Optional[Tuple[str, str, str]]:
    # agy keeps reporting tool_use (or idle, when a subagent is the one asking)
    # while a tool call waits for approval, so this flag outranks the state.
    if data.get("tool_confirmation_pending") is True:
        return "✋", BOLD + C_YELLOW, "approval"
    state = str(data.get("agent_state") or "").lower()
    entry = _AGENT_STATES.get(state)
    if not entry:
        return None
    glyph, label = entry
    colors = {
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

# Layouts return their lines as one string. `tight` trades detail for width:
# 1 shortens long paths and hides an empty artifact count, 2 also halves the
# bars, clips the path and branch further and shortens count labels, 3 also
# drops the quota reset times.

def _join(lines: List[str]) -> str:
    return "\n".join(f"{line}{CLR}" for line in lines)

def _context_pct(data: Dict[str, Any]) -> float:
    return round(_num(_safe_dict(data.get("context_window")).get("used_percentage")), 6)

def _pct_disp(text: str, pct: float, color: Any) -> str:
    return f"{BOLD}{_ansi(color(pct))}{text}{RESET}{_warn_icon(pct)}"

def _context_disp(data: Dict[str, Any], *, size: str, tight: int = 0) -> str:
    pct = _context_pct(data)
    value = _pct_disp(_pct_text(pct), pct, get_context_color)
    if size == "micro":
        return f"{C_PINK}Ctx{RESET} {value}"
    label = "Context" if size == "medium" else "Ctx"
    return f"🧠 {C_PINK}{label}{RESET} {generate_bar(pct, 5 if tight >= 2 else 10, 'ctx')} {value}"

def _quota_disp(bucket: Dict[str, Any], kind: str, *, size: str, tight: int = 0) -> str:
    used = _quota_used(bucket)
    pct = used or 0.0
    color, label_color, label, icon, reset_style = (
        (get_5h_color, C_LAVENDER, "5H", "⏱️", "%H:%M") if kind == "5h"
        else (get_7d_color, C_YELLOW, "7D", "📅", "%a")
    )
    value = _pct_disp(_quota_text(bucket), pct, color)
    if size == "micro":
        return f"{label_color}{label}{RESET} {value}"

    width = 5 if tight >= 2 else (12 if size == "large" else 10)
    bar = f"{C_SUBTEXT}{'─' * width}{RESET}" if used is None else generate_bar(pct, width, kind)
    reset = _reset_text(bucket, reset_style) if used is not None and tight < 3 else ""
    suffix = f" ({reset})" if reset else ""
    if size == "large":
        return f"{icon} {label} Quota: {value} [{bar}]{suffix}"
    return f"{label_color}{label}{RESET} {bar} {value}{suffix}"

def _quota_disps(data: Dict[str, Any], *, size: str, tight: int = 0) -> List[str]:
    weekly, five_hour = find_quota_buckets(data)
    return [
        _quota_disp(five_hour, "5h", size=size, tight=tight),
        _quota_disp(weekly, "7d", size=size, tight=tight),
    ]

def _usage_line(data: Dict[str, Any], *, size: str, tight: int) -> str:
    return f" {_pipe()} ".join(filter(None, [
        _context_disp(data, size=size, tight=tight),
        *_quota_disps(data, size=size, tight=tight),
        _banked_resets(data, size=size),
    ]))

def _vcs_fallback(data: Dict[str, Any]) -> Tuple[str, Dict[str, int], str]:
    """Fallback to agy's vcs field for --remote-agent sessions or non-git VCS."""
    vcs = _safe_dict(data.get("vcs"))
    raw_branch = vcs.get("branch")
    branch = _sanitize(raw_branch).strip() if isinstance(raw_branch, str) else ""
    if not branch:
        return "", dict(_NO_GIT_COUNTS), ""
    dirty = vcs.get("dirty")
    if dirty is True:
        return branch, dict(_NO_GIT_COUNTS), "📝"
    if dirty is False:
        return branch, dict(_NO_GIT_COUNTS), f"{C_GREEN}✅{RESET}"
    return branch, dict(_NO_GIT_COUNTS), ""

def _workspace(data: Dict[str, Any]) -> Tuple[str, Tuple[str, Dict[str, int], str]]:
    """(cwd, git status), kept on `data` so refitting doesn't rerun git."""
    if "_workspace" not in data:
        raw_cwd = _safe_dict(data.get("workspace")).get("current_dir")
        if not isinstance(raw_cwd, str) or not raw_cwd.strip():
            raw_cwd = data.get("cwd")
        cwd = raw_cwd if isinstance(raw_cwd, str) and raw_cwd.strip() else os.getcwd()
        # agy sends these states while it still asks whether you trust the
        # folder, and git runs commands named in a repo's own settings.
        untrusted = data.get("agent_state") in ("authenticating", "initializing")
        if untrusted:
            git = ("", dict(_NO_GIT_COUNTS), "")
        else:
            git = get_git_status(cwd)
            if not git[0]:
                git = _vcs_fallback(data)
        data["_workspace"] = (cwd, git)
    return data["_workspace"]

def _branch_label(branch: str, tight: int) -> str:
    clean = _sanitize(branch)
    return _clip(clean, 20) if tight >= 2 else clean

def _branch_disp(branch: str, counts: Dict[str, int], tight: int) -> str:
    return f"{C_GREEN}🌿({_branch_label(branch, tight)}){RESET}{format_git_sync(counts)}" if branch else ""

def render_small(data: Dict[str, Any], tight: int = 0) -> str:
    model_name = _format_model_name(data, size="small")
    state_str = _format_agent_state(data, include_label=False)
    model_disp = f"{_model_icon(data)} {BOLD}{C_TEAL}{model_name}{RESET}{state_str}"

    cwd, (branch, counts, dirty_disp) = _workspace(data)
    dir_path = format_dir_path(cwd, max_len=20 if tight >= 2 else 40)
    artifacts, tasks = _num(data.get("artifact_count")), _num(data.get("task_count"))
    exec_mode = resolve_execution_mode(data)
    location = " ".join(filter(None, [
        f"📂 {C_SUBTEXT}{dir_path}{RESET}",
        _branch_disp(branch, counts, tight),
        f"{C_LAVENDER}📄{artifacts}{RESET}" if artifacts > 0 else "",
        f"{C_PEACH}⚙️{tasks}{RESET}" if tasks > 0 else "",
        dirty_disp,
        f"{mode_color(exec_mode)}🎯 {exec_mode.upper()}{RESET}" if exec_mode not in _QUIET_MODES else "",
    ]))
    return _join([f"{model_disp} {_pipe()} {location}", _usage_line(data, size="small", tight=tight)])

def render_medium(data: Dict[str, Any], tight: int = 0) -> str:
    sep = _pipe()
    model_name = _format_model_name(data, size="medium")
    state_str = _format_agent_state(data, include_label=True)

    artifacts, tasks = _num(data.get("artifact_count")), _num(data.get("task_count"))
    exec_mode = resolve_execution_mode(data)
    line1 = [f"{_model_icon(data)} {BOLD}{C_TEAL}{model_name}{RESET}{state_str}"]
    if artifacts > 0:
        line1.append(f"{C_LAVENDER}📄{'' if tight >= 2 else ' Artifacts '}{artifacts}{RESET}")
    if tasks > 0:
        line1.append(f"{C_PEACH}⚙️{'' if tight >= 2 else ' Tasks '}{tasks}{RESET}")
    if len(line1) == 1 and not tight:
        line1.append(f"{C_SUBTEXT}📄 Artifacts 0{RESET}")
    if exec_mode not in _QUIET_MODES:
        line1.append(f"🎯 {mode_color(exec_mode)}{exec_mode.upper()}{RESET}")

    cwd, (branch, counts, dirty_disp) = _workspace(data)
    dir_path = format_dir_path(cwd, max_len=24 if tight >= 2 else 48)
    line2 = " ".join(filter(None, [
        f"📂 {C_SUBTEXT}{dir_path}{RESET}",
        _branch_disp(branch, counts, tight),
        dirty_disp,
    ]))

    return _join([f" {sep} ".join(line1), line2, _usage_line(data, size="medium", tight=tight)])

def render_large(data: Dict[str, Any], tight: int = 0) -> str:
    sep = _pipe()
    model_name = _format_model_name(data, size="large")
    model_disp = f"{_model_icon(data)} Model: {BOLD}{C_TEAL}{model_name}{RESET}"

    info = _agent_state_info(data)
    state_icon, _, state_label = info if info else ("💤", "", "idle")
    state_color = BOLD + C_YELLOW if state_label == "approval" else C_PINK
    state_disp = f"{state_icon} State: {state_color}{state_label.upper()}{RESET}"

    exec_mode = resolve_execution_mode(data)
    mode_name = "REQUEST REVIEW" if exec_mode in ("", "default") else exec_mode.upper()
    mode_disp = f"🎯 Mode: {mode_color(exec_mode)}{mode_name}{RESET}"
    art_disp = f"📄 Artifacts: {C_LAVENDER}{_num(data.get('artifact_count'))}{RESET}"
    tasks = _num(data.get("task_count"))
    line1_parts = [model_disp, state_disp, art_disp]
    if tasks > 0:
        line1_parts.append(f"⚙️ Tasks: {C_PEACH}{tasks}{RESET}")
    line1_parts.append(mode_disp)
    line1 = f" {sep} ".join(line1_parts)

    cwd, (branch, counts, dirty_disp) = _workspace(data)
    line2 = f"📂 Workspace: {C_SUBTEXT}{format_dir_path(cwd, max_len=48 if tight else None)}{RESET}"
    if branch:
        branch_disp = f"{C_GREEN}{_branch_label(branch, tight)}{RESET}{format_git_sync(counts)}"
        staged, unstaged, untracked, conflicted = (
            counts[key] for key in ("staged", "unstaged", "untracked", "conflicted")
        )
        if not dirty_disp:
            git_disp = f"🌿 Git: {branch_disp}"
        elif not any((staged, unstaged, untracked, conflicted)):
            if "📝" in dirty_disp:
                git_disp = f"🌿 Git: {branch_disp} {C_YELLOW}📝 Modified{RESET}"
            else:
                git_disp = f"🌿 Git: {branch_disp} {C_GREEN}✅ Clean{RESET}"
        else:
            conflict_part = f", conflicted: {C_RED}{conflicted}{RESET}" if conflicted else ""
            status_label = f"{C_RED}⚠️ Conflict{RESET}" if conflicted else f"{C_YELLOW}📝 Modified{RESET}"
            git_disp = (
                f"🌿 Git: {branch_disp} "
                f"(staged: {C_GREEN}{staged}{RESET}, unstaged: {C_YELLOW}{unstaged}{RESET}, untracked: {C_SUBTEXT}{untracked}{RESET}{conflict_part}) "
                f"{status_label}"
            )
        line2 += f" {sep} {git_disp}"

    ctx = _safe_dict(data.get("context_window"))
    ctx_pct = _context_pct(data)
    used_tok = _num(ctx.get("total_input_tokens")) + _num(ctx.get("total_output_tokens"))
    ctx_size = _num(ctx.get("context_window_size"))
    used_k = f"{used_tok/1000.0:.1f}k" if used_tok > 0 else "0k"
    if ctx_size > 0:
        if ctx_size >= 1_000_000:
            denom = 1048576.0 if ctx_size % 1048576 == 0 else 1_000_000.0
            size_m = f"{ctx_size/denom:.1f}M"
        else:
            size_m = f"{ctx_size/1000.0:.0f}k"
        ctx_detail = f"({used_k} tokens, {size_m} window)"
    else:
        ctx_detail = f"({used_k} tokens)"
    # Not "used / size": since 1.5.30 agy's percentage is relative to the
    # auto-compaction limit, so it doesn't equal tokens over window size.
    line3 = (
        f"🧠 Context Window: {_pct_disp(_pct_text(ctx_pct, 1), ctx_pct, get_context_color)} "
        f"[{generate_bar(ctx_pct, 20, 'ctx')}] {ctx_detail}"
    )
    # The quota line is already the widest one; this one has room.
    banked = _banked_resets(data, size="large")
    if banked:
        line3 += f" {sep} {banked}"

    line4 = f" {sep} ".join(_quota_disps(data, size="large", tight=tight))
    return _join([line1, line2, line3, line4])

def render_micro(data: Dict[str, Any], tight: int = 0) -> str:
    """1-line, no-bars layout for very cramped panes (tmux/screen status
    bars, split panes): model name plus Ctx/5H/7D percentages only, and a ✋
    while agy waits for an approval. `tight` 1 clips the model name and 2
    leaves only its icon."""
    model_name = "" if tight >= 2 else _format_model_name(data, size="micro")
    if tight == 1:
        model_name = _clip(model_name, 12)
    model_disp = _model_icon(data) + (f" {BOLD}{C_TEAL}{model_name}{RESET}" if model_name else "")
    if data.get("tool_confirmation_pending") is True:
        model_disp += _format_agent_state(data, include_label=False)
    return _join([f" {_pipe()} ".join([
        model_disp, _context_disp(data, size="micro"), *_quota_disps(data, size="micro"),
    ])])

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

# Widest first. Within a size, optional detail goes before the size steps down.
_FIT_ORDER = [
    ("large", 0), ("large", 1),
    ("medium", 0), ("medium", 1), ("medium", 2), ("medium", 3),
    ("small", 0), ("small", 2), ("small", 3),
    ("micro", 0), ("micro", 1), ("micro", 2),
]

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

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

def visible_width(line: str) -> int:
    """Terminal columns `line` takes up, ignoring its color codes."""
    width = 0
    previous = 0
    for char in _ANSI_RE.sub("", line):
        if char == "\ufe0f":  # emoji presentation: ⚠, ⚙ and ⏱ widen to 2
            if previous == 1:
                width += 1
                previous = 2
            continue
        if unicodedata.combining(char) or unicodedata.category(char) in ("Mn", "Me", "Cf"):
            continue
        previous = 2 if unicodedata.east_asian_width(char) in "WF" else 1
        width += previous
    return width

def fit_layout(size: str, data: Dict[str, Any]) -> str:
    """Render `size`, or the most detailed layout below it that fits, so lines
    don't wrap in a narrow pane. "terminal_width" in the payload is the real
    width agy reports; older versions don't send it, so the terminal is probed
    instead. micro with only the model icon is the last resort, used even if
    it doesn't fit.
    """
    width = data.get("terminal_width")
    if isinstance(width, bool) or not isinstance(width, int) or width <= 0:
        width = get_terminal_width()
    rendered = ""
    for candidate, tight in _FIT_ORDER[_FIT_ORDER.index((size, 0)):]:
        rendered = RENDERERS[candidate](data, tight)
        if all(visible_width(line) <= width for line in rendered.split("\n")):
            break
    return rendered

# Quota block from an agy 1.1.25 statusline payload, so the selftest exercises
# the real key spelling and the real value encoding (remaining_fraction, not
# used_percentage) rather than an invented shape. Only the year is changed:
# usage whose reset has passed isn't shown.
_LIVE_QUOTA = {
    "3p-5h": {"remaining_fraction": 1, "reset_time": "2099-09-04T04:13:30Z", "reset_in_seconds": 13639},
    "3p-weekly": {"remaining_fraction": 1, "reset_time": "2099-09-10T23:13:30Z", "reset_in_seconds": 600439},
    "gemini-5h": {"remaining_fraction": 0.9045697, "reset_time": "2099-09-04T03:45:44Z", "reset_in_seconds": 11973},
    "gemini-weekly": {"remaining_fraction": 0.9840949, "reset_time": "2099-09-10T22:45:44Z", "reset_in_seconds": 598773},
}

def _test_bucket_scoping() -> bool:
    """The active model must select its own group's buckets, not whichever
    happens to be first in the payload. agy emits the 3p-* pair first, so a
    broken group hint still looks correct for Claude/GPT and only shows up
    as a wrong number on Gemini — check both directions.
    """
    cases = [
        ("Gemini 3.8 Flash (High)", "gemini-weekly", "gemini-5h"),
        ("Gemini Helium (High)", "gemini-weekly", "gemini-5h"),
        ("Helium (High)", "gemini-weekly", "gemini-5h"),
        ("Gemini 4 Hydrogen (XHigh)", "gemini-weekly", "gemini-5h"),
        ("Gemini 4 Neon (High)", "gemini-weekly", "gemini-5h"),
        ("Gemini 4 Carbon (Medium)", "gemini-weekly", "gemini-5h"),
        ("Gemini 4 Argon (Medium)", "gemini-weekly", "gemini-5h"),
        ("Orchestrator (Neon)", "gemini-weekly", "gemini-5h"),
        ("Orchestrator (Carbon)", "gemini-weekly", "gemini-5h"),
        ("Orchestrator (Argon)", "gemini-weekly", "gemini-5h"),
        ("Orchestrator (Opus)", "3p-weekly", "3p-5h"),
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
        {"model": "bare-string-model", "agent_state": "tool_use", "tool_confirmation_pending": True},
        {
            "model": None, "agent_state": None, "vcs": "git", "artifact_count": None, "task_count": None,
            "context_window": {"used_percentage": None, "total_input_tokens": None, "context_window_size": None},
            "quota": {"gemini-5h": {"remaining_fraction": None}, "gemini-weekly": None},
        },
    ]
    ok = _test_bucket_scoping()
    for size in RENDERERS:
        for theme in THEMES:
            apply_theme(theme)
            for payload in sample_payloads:
                try:
                    RENDERERS[size](dict(payload))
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
    args = sys.argv[1:]
    if "--refresh-quota" in args:
        sys.exit(refresh_quota())
    size = "large"
    theme = DEFAULT_THEME
    selftest_mode = False
    no_autoshrink_flag = False
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--size" and i + 1 < len(args):
            size = args[i + 1].lower()
            i += 2
            continue
        if arg.startswith("--size="):
            size = arg.split("=", 1)[1].lower()
        elif arg == "--theme" and i + 1 < len(args):
            theme = args[i + 1].lower()
            i += 2
            continue
        elif arg.startswith("--theme="):
            theme = arg.split("=", 1)[1].lower()
        elif arg == "--selftest":
            selftest_mode = True
        elif arg == "--no-autoshrink":
            no_autoshrink_flag = True
        i += 1
    apply_theme(theme)

    if selftest_mode:
        sys.exit(0 if selftest() else 1)

    size = canonical_size(size)
    data = read_stdin_json()
    if os.environ.get("AGY_STATUSLINE_DUMP") == "1":
        save_payload(data)
    autoshrink = not no_autoshrink_flag and os.environ.get("AGY_STATUSLINE_NO_AUTOSHRINK") != "1"

    try:
        apply_live_quota(data)
        print(fit_layout(size, data) if autoshrink else RENDERERS[size](data))
    except Exception:
        # Antigravity's payload schema is undocumented and can change without
        # notice — never let a render bug take down the whole prompt line.
        print(f"🤖 agy{CLR}")

if __name__ == "__main__":
    main()
