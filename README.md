# Antigravity CLI Statusline

A themeable statusline for [Antigravity CLI](https://antigravity.google/) (`agy`): model, permission mode, git status, context window, and usage quota, all at a glance. 4 sizes, 5 themes, auto-shrinks to fit narrow terminals.

![micro](images/micro.png)
![small](images/small.png)
![medium](images/medium.png)
![large](images/large.png)

## Install

```bash
curl -fsSL https://raw.githubusercontent.com/Hadisd/agy-statusline/main/install.sh | bash
```

The installer asks for size, theme, and effort style. Or skip the prompts by
specifying all three directly:

```bash
curl -fsSL https://raw.githubusercontent.com/Hadisd/agy-statusline/main/install.sh | bash -s -- medium dracula bars
```

Or from a local clone:

```bash
git clone https://github.com/Hadisd/agy-statusline.git && cd agy-statusline
bash install.sh                       # choose size, theme, and effort style
bash install.sh medium dracula bars   # or specify all three directly
```

Restart `agy` afterward. Re-running swaps the previous install and keeps your other `statusLine` options, such as `padding`. Settings are backed up whenever they change; the installer keeps the oldest backup and the newest five.

**Themes:** `mocha` (default), `tokyo-night`, `nord`, `dracula`, `gruvbox`. They recolor everything, including the quota gradient bars.

![gruvbox theme](images/gruvbox.png)

## Sizes

| Size | Lines | Shows |
|---|---|---|
| `micro` | 1 | Model + Ctx/5H/7D % only (plus ✋ when approval is needed) |
| `small` | 2 | Compact layout, key info |
| `medium` | 3 | Balanced layout with brand, state, path & quota |
| `large` | 4 | Full detail: token numbers & quota bars |

**Auto-shrinks** when the rendered lines are wider than the terminal. It first drops optional detail (long paths and bar width, then reset times), then steps down large→medium→small→micro, where it shortens the model name and finally shows only its icon. The width is the `terminal_width` agy reports, or `/dev/tty` on versions that don't send it. Disable with `--no-autoshrink` / `AGY_STATUSLINE_NO_AUTOSHRINK=1`.

## What it shows

✋ a tool call waiting for your approval, including one from a subagent · 🤖 model (`🎼` for Orchestrator, compact in `micro`/`small`/`medium`, e.g., `🎼 Orchestrator · Neon`) · 🎯 permission mode (plan/accept-edits; `large` also names Auto and Request review) · 📂 path · 🌿 git branch + dirty status · 📄/⚙️ artifact & task counts · 🧠 context window · 5H/7D quota bars with the time or day they reset (7D adds `HH:MM` inside 24h, e.g. `Sun 08:54`; scoped to the active model's group) · ⚠️ once any of those crosses 90% · 🎫 banked quota resets you hold (not in `micro`; green once one can be used now, `⏳` / expiry time within 24h).

Choose an effort style during installation:

| Style | Low | Medium | High | XHigh | Max |
|---|---|---|---|---|---|
| `original` | `(Low)` | `(Medium)` | `(High)` | `(XHigh)` | `(Max)` |
| `dots` (default) | `●○○` | `●●○` | `●●●` | `●●●+` | `●●●⚡` |
| `bars` | `▰▱▱` | `▰▰▱` | `▰▰▰` | `▰▰▰+` | `▰▰▰⚡` |
| `minimal` | `L` | `M` | `H` | `XH` | `MAX` |

Your choice is saved in the installed wrapper. Set `AGY_STATUSLINE_EFFORT_STYLE`
to override it; `text` also works as an alias for `original`. Models without
these effort labels keep their names. Older install commands that omit the
style use dots when run without an interactive terminal.

The Git segment in `small`, `medium`, and `large` shows upstream differences:
`↑2 ↓1` means two commits to push and one to pull. Counts use the upstream
history from your last fetch; zero counts and branches without an upstream
show no arrows. If `git status` needs more than 2 seconds, as it can in a huge
repo, only the branch name is shown. Until you answer `agy`'s question whether
you trust a folder, the statusline doesn't run Git in it, because a repo's own
settings can name commands for Git to run.

Quota bars show **used** quota. For example, `/usage` reporting 69% remaining
corresponds to 31% used in the statusline. Percentages round down, so `100%`
means the limit is fully used. When `/usage` reports a separate
Argon weekly bucket on Pro plans it is selected automatically; otherwise Argon
and Orchestrator models share the Gemini buckets, and any missing 5H limit
displays `N/A`. So do both limits when you use a custom model, which has none.

`agy` keeps the quota of an active session up to date, but a session that sat
idle keeps sending its old numbers. So while you work, the statusline also runs
`agy usage --json` in the background every 5 minutes, shares the result between
your sessions, and shows whichever number is newer. This uses the CLI's existing
login and built-in quota command, and the prompt draws immediately while the
check runs. It needs `agy` 1.5.22 or newer on your `PATH`; without it you see
the session's own numbers. `⌛` marks a saved number older than ten minutes. An
unavailable quota displays `N/A`, rather than a false zero, and so does a limit
that has reset until its new number arrives.

Each check starts your MCP servers for a few seconds. Set
`AGY_STATUSLINE_LIVE_QUOTA=0` to turn it off and use only the session's own
numbers. To check right now, run
`python3 scripts/statusline_engine.py --refresh-quota`.

No Nerd Font needed: every glyph is a standard emoji/Unicode block.

## Requirements

`python3` 3.9+ (usually preinstalled) and `jq` (auto-installed by the installer if missing).

## Debugging

Start agy with `AGY_STATUSLINE_DUMP=1 agy` and the statusline saves the latest
payload agy sent it to `~/.cache/agy-statusline/payload.json`. Only you can read
the file, because the payload includes your email address and conversation
title. Delete it when you're done.

## Development

`python3 scripts/statusline_engine.py --selftest` renders every size × theme combo against a few sample payloads and reports failures.

`python3 -m unittest discover -s tests -v` checks Git sync indicators, installer
choices and settings handling, layout fitting, quota selection, and background refresh using temporary local repos,
config directories, and a stand-in for the external `agy` command. CI runs both on Linux and macOS.

## Uninstall

Remove `statusLine` from `~/.gemini/antigravity-cli/settings.json` (backup exists from install) and delete `statusline.sh` + `statusline_engine.py` from that same directory.

## Thanks

Forked from [AwesomeJun/CC-statusline](https://github.com/AwesomeJun/CC-statusline) and rewritten for [Antigravity CLI's statusline payload](https://antigravity.google/docs/cli/statusline). Thanks to [AwesomeJun](https://github.com/AwesomeJun) for the original layout and installer design this was built on.
