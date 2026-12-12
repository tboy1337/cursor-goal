# Failure modes

Read this when a goal stalls. Installers already run `manage doctor` and refuse to succeed on hard FAIL. Re-run doctor when diagnosing stalls.

| Symptom | Likely cause | Action |
|---------|--------------|--------|
| Goal ends quickly with low `turns_used` | `wake_budget` exhausted | Raise `--wake-budget` or interval |
| Hooks UI `{}` but `last-stop-response.json` has followup | Cursor stdout race | Rely on wake loop (stop stamps do not suppress wake) |
| Wake armed but no continuation | Loop not started / notify not attached | Start `command` from `GOAL_WAKE_REQUIRED` with `notify_on_output` |
| Create/resume exit 1, status paused | Wake arm failed | Fix data-dir/ACL, then `manage resume` |
| Double continuation soon after manual `wake tick` | Wake→wake coalesce on `tick` only | Expected; loop cadence is unchanged |
| `manage status` ACTION REQUIRED / exit 1 / doctor FAIL wake | `continuation_ready=false` while pursuing **and not native** | Blocking: start wake loop, confirm `continuation_ready=true` |
| Native status line stays active after `manage done` | Forgot `UpdateGoal complete` | Call UpdateGoal complete; do not reverse the done order |
| Create refused (shell metacharacters) | `shell_ok=false` + shell-mode `--test` | Pass `--allow-shell` or use an argv-safe `--test` |
| Doctor FAIL classic + marketplace | Stacked install paths | Uninstall classic hooks **or** disable marketplace plugin |
| Marketplace hooks fail on Windows | Missing absolute `CURSOR_GOAL_PYTHON` | Set absolute env (required for doctor OK) or prefer `install-goal.ps1` |
| Validation refused (shell) | `--deny-shell` or `CURSOR_GOAL_DENY_SHELL` | Use argv-safe `--test` or allow shell |
| Doctor FAIL insecure data dir | World-writable `CURSOR_GOAL_DATA` | `chmod 700` / private path |
| Doctor / harness-cmd FAIL missing run_goal.py | Skill/plugin tree not installed | Run installer or set `CURSOR_GOAL_HOME` / `CURSOR_PLUGIN_ROOT` |

Prefer argv-safe `--test` commands. New goals default to deny-shell (`shell_ok=false`); use `--allow-shell` only when needed. Shell mode is reported in `manage status` / `doctor`. Use `--deny-shell` or `CURSOR_GOAL_DENY_SHELL=1` to force argv-only.
