# Platform Compatibility

cursor-goal targets **Cursor IDE only**. The harness is a **Python 3.11+** package; agent protocol and native `CreateGoal` layering (or stop-hook auto-continuation) are Cursor-specific. Codex origin is `/goal` (`codex-rs/ext/goal`). This repo installs `/cursor-goal` and uses Cursor's native `CreateGoal` / `UpdateGoal` tools when they are available. Cursor's `/goal` command stays the built-in default.

**Install:** `./scripts/install-goal.sh` or `.\scripts\install-goal.ps1` from a full clone (see [install.md](install.md)).

Also: [known-limitations.md](known-limitations.md) · [troubleshooting.md](troubleshooting.md)

## Compatibility Matrix

| Platform | Agent Defs | Subagent Tool | Stop / subagentStop Hooks | Tested |
|----------|------------|---------------|---------------------------|--------|
| Cursor IDE (Unix) | `goalKeeper.md` + `goal-evaluator.md` + `goal-auditor.md` | `Task` | `hooks.json` → `stop_hook.py` (both events) | **Harness YES**; hook followups documented and primary; occasional stdout-capture race — arm wake as a best-effort supplement |
| Cursor IDE (Windows) | same | `Task` | `stop_hook.cmd` (+ drain), both events | Harness YES; race mitigated; wake is a recommended best-effort supplement ([research](cursor-windows-stop-hook-race.md)) |
| Teams marketplace plugin | same | `Task` | Dual `stop_hook.cmd` + `python3` + singleflight/dedupe, both events | Harness YES; set absolute `CURSOR_GOAL_PYTHON` (doctor requires it on Windows marketplace) |
| Cursor CLI | same | `Task` | `hooks.json` | NO (E2E) |

## Installed Layout

```
.cursor/agents/goalKeeper.md       → ~/.cursor/agents/goalKeeper.md
.cursor/agents/goal-evaluator.md   → ~/.cursor/agents/goal-evaluator.md
.cursor/agents/goal-auditor.md     → ~/.cursor/agents/goal-auditor.md
.cursor/skills/cursor-goal/SKILL.md       → ~/.cursor/skills/cursor-goal/SKILL.md
.cursor/skills/cursor-goal/references/*   → ~/.cursor/skills/cursor-goal/references/
.cursor/skills/cursor-goal/scripts/*      → ~/.cursor/skills/cursor-goal/scripts/
src/cursor_goal/                   → ~/.cursor/skills/cursor-goal/cursor_goal/
~/.cursor/hooks.json               → stop, subagentStop (matcher: goal-evaluator and goal-auditor)
                                   → (Unix) <python> -u …/stop_hook.py
                                   → (Windows) …/stop_hook.cmd
VERSION                            → ~/.cursor/skills/cursor-goal/VERSION
                                   → file text is the running package version
                                     (install / sync-plugin-tree rewrite it;
                                      doctor FAILs when it differs from the
                                      package — not one frozen stamp)
```

## Maker ≠ Checker (multi-model)

| Role | Model | Mechanism |
|------|--------|-----------|
| Worker | Session model | Skill + `goalKeeper` (`model: inherit`) |
| Remaining-work auditor | Session model (`inherit`) | `goal-auditor` via `Task` |
| Evaluator | `CURSOR_GOAL_EVAL_MODEL` or default `grok-4.7-low` | `goal-evaluator` via `Task` |
| Continuation | N/A (no LLM) | `stop` + `subagentStop` hooks (`followup_message`, documented, primary) + wake watchdog (`AGENT_GOAL_WAKE`, undocumented, best-effort) |

Resolve Task spawn parameters from the harness (do not hardcode a premium model):

```bash
python3 -u ~/.cursor/skills/cursor-goal/scripts/run_goal.py eval spawn-config
# → {"subagent_type":"goal-evaluator","model":"grok-4.7-low","model_fallbacks":["grok-4.7-low","grok-4.7-medium","grok-4.7-high","grok-4.7-xhigh"],"readonly":true}
python3 -u ~/.cursor/skills/cursor-goal/scripts/run_goal.py eval audit-spawn-config
# → {"subagent_type":"goal-auditor","model":"inherit","readonly":true}
```

`fast` is **not** a valid Cursor `model` ID — it is only a bracket parameter on a real model (e.g. `composer-2.5[fast=false]`). Setting `CURSOR_GOAL_EVAL_MODEL=fast` is treated as a known-invalid legacy value: it logs a warning and falls back to the default rather than being passed through, and `manage doctor` hard-fails on it. Pass spawn-config `model` to Task as a plain slug. The default `grok-4.7-low` is low effort at standard speed. `grok-4.7-medium`, `grok-4.7-high`, and `grok-4.7-xhigh` are the other standard-speed efforts. If Task rejects a Grok slug, `eval select-model --allowed` walks those efforts, then the `*-fast` slugs, then `inherit`. A rejected non-Grok override exits 1 instead of switching family. The rejection lists `Allowed model slugs` one per line. Task rejects bracket parameters, and plugin agents ignore frontmatter `model:`. On Plus, and on the legacy Start plan, Grok 4.7 is fixed at medium effort and standard speed. If the worker session is also Grok 4.7, maker and checker share that base model; set `CURSOR_GOAL_EVAL_MODEL` to another plain model ID when a different family is required. On legacy request-based Cursor plans without Max Mode, Task subagents may still run on a Cursor-selected model regardless of the requested `model` — `spawn-config` reflects the *requested* model, not a runtime guarantee. See [Cursor subagents](https://cursor.com/docs/subagents.md).

## Environment Variables

| Variable | Purpose |
|----------|---------|
| `CURSOR_GOAL_DATA` | Absolute override for `~/.cursor-goal/data` |
| `CURSOR_GOAL_HOME` | Absolute override for skill/home resolution used by path helpers (when set) |
| `CURSOR_GOAL_NATIVE` | Debug/test escape hatch: when `0`/`false`/`off`, skip native CreateGoal continuation and use hooks plus wake |
| `CURSOR_PLUGIN_ROOT` | Set by the Cursor plugin host for marketplace installs; skill/hook paths under the plugin tree |
| `CURSOR_GOAL_SMOKE_BASE` | Absolute base directory for install-smoke / wake-smoke temp trees (avoids macOS `/var` → `/private/var` symlink doctor FAILs) |
| `CURSOR_GOAL_PYTHON` | Absolute Python 3.11+ interpreter for marketplace/classic Windows `.cmd` launchers (required for reliable Teams marketplace on Windows) |
| `CURSOR_GOAL_EVAL_MODEL` | Evaluator model slug for `eval spawn-config` (default `grok-4.7-low`; `fast` is a known-invalid legacy value that falls back to the default) |
| `CURSOR_GOAL_VALIDATE_TIMEOUT_SEC` | `eval validate` timeout in seconds (default 600; clamped to 25–3600). Invalid values fall back to 600 |
| `CURSOR_GOAL_LOG` | Log level (`WARNING` default; invalid values fall back to WARNING). `last-stop-response.json` is always written on stop emit (redacted) |
| `CURSOR_GOAL_LOG_FILE` | Optional durable log path, or `1`/`.` for `cursor-goal.log` under the data dir |
| `CURSOR_GOAL_STOP_DRAIN_MS` | Stop-hook stdout drain delay before exit (default ~250 on Windows, ~100 elsewhere; max 2000) |
| `CURSOR_GOAL_WAKE` | When `0`/`false`/`off`, disable wake watchdog arming |
| `CURSOR_GOAL_WAKE_INTERVAL_S` | Wake loop interval seconds (default 15, min 5, max 600) |
| `CURSOR_GOAL_ALLOW_DEAD_WAKE` | When `1`/`true`/`yes`/`on`, silence the wake-dead warning from `eval validate`, `prompt`, `spawn-config`, `audit-prompt`, and `audit-spawn-config` (they already continue by default) |
| `CURSOR_GOAL_REQUIRE_WAKE` | When `1`/`true`/`yes`/`on`, those same eval commands **refuse** (exit 1) while pursuing without a live wake loop, instead of only warning |
| `CURSOR_GOAL_ALLOW_ANY_WORKDIR` | When set, allow `--workdir` outside the create-time process cwd (still rejects symlink/junction/reparse) |
| `CURSOR_GOAL_DENY_SHELL` | When `1`/`true`/`yes`/`on`, refuse shell-mode validation (argv only) |
| `CURSOR_GOAL_LOG_SECRETS` | When set, DEBUG may log full validation commands (default: never) |
| `CURSOR_GOAL_SKIP_ACL` | When set, skip Windows `icacls` data-dir harden (used by tests) |

## Harness Commands

Paths below are `…/run_goal.py` (classic or `manage harness-cmd`). `cursor-goal --help` is the same command set.

| Command | Purpose |
|---------|---------|
| `parse "<input>"` | Parse `/cursor-goal` input to JSON |
| `manage <subcommand>` | Goal lifecycle (table below) |
| `eval <subcommand>` | Evaluator and remaining-work auditor (table below) |
| `stop` | Cursor `stop` / `subagentStop` hook (stdin JSON to stdout JSON) |
| `wake <subcommand>` | Wake watchdog (table below) |
| `--version` / `version` | Print the running package version |

### `manage`

| Subcommand | Purpose |
|------------|---------|
| `create "<condition>"` | Create a goal. Flags: `--test`, `--budget`, `--wake-budget`, `--workdir`, `--allow-shell`, `--deny-shell`, `--force`, `--native`, `--no-native`. Success with native prints `Native continuation: true` |
| `status` | State report. Always prints `Native continuation: true` or `false`, and `Audit scope: broad (confirm-pass required)` or `Audit scope: narrow`. That Audit scope line is authoritative |
| `doctor` | Install / health diagnostics |
| `harness-cmd` | Resolved `run_goal.py` and wake-loop invocation |
| `native-on` | Record CreateGoal success when create omitted `--native`. Disarms wake. Prints `[goal] Native continuation recorded.` `CURSOR_GOAL_NATIVE=0` refuses it |
| `pause` | Pause auto-continuation (user `/cursor-goal pause` only) |
| `resume` | Resume a paused or blocked goal |
| `update "<condition>"` | Change the condition in place (invalidates CLEAR+YES) |
| `blocked "<reason>"` | Record an impasse. Exit 0 and `Goal blocked after N consecutive turns` when status becomes `blocked` (third same reason). Exit 1 and `Block recorded (N/3)` while status stays `pursuing` (the streak was stored). Exit 1 with `Cannot record blocked` or `No active goal` means nothing was stored |
| `done` | Mark achieved (YES + CLEAR; validation exit 0 when a command is set; broad also needs confirm-pass). `--force` is logged recovery |
| `clear` | Remove the goal |

### `eval`

Every subcommand except `help` refuses an insecure data directory. `validate`, `prompt`, `spawn-config`, `audit-prompt`, and `audit-spawn-config` also run the wake-dead check (warning by default; exit 1 only when `CURSOR_GOAL_REQUIRE_WAKE=1`).

| Subcommand | Purpose |
|------------|---------|
| `validate` | Run `validation_command`; persist output |
| `prompt` | Evaluator prompt from `goal.json`. Optional `--work-summary` |
| `spawn-config` | JSON Task params for `goal-evaluator` |
| `audit-prompt` | Remaining-work auditor prompt (no work summary). `--confirm` is the broad confirm-pass |
| `audit-spawn-config` | JSON Task params for `goal-auditor` (`inherit`, readonly) |
| `parse-result` | Parse YES/NO from `"<output>"`, `--stdin`, or `@file`. Optional `--allow-cwd`. Auto-signal on YES. Prefer `--stdin` on Windows |
| `parse-audit` | Parse CLEAR/REMAINING the same way. Optional `--confirm`. Auto-signal on CLEAR |
| `signal` | Record a YES-bound signal. Prefer `parse-result`. `--force` is recovery |
| `check` | Verify the evaluator ran (exit 0/1) |

### `wake`

| Subcommand | Purpose |
|------------|---------|
| `arm` | Write `wake.json`. Optional `--interval N` |
| `tick` | Emit `AGENT_GOAL_WAKE` when the goal is pursuing |
| `disarm` | Stop the loop (if any) and clear wake state |
| `status` | Print wake status JSON |
| `loop` | Sleep/tick until disarmed or not pursuing. Optional `--interval N` |

State: `~/.cursor-goal/data/goal.json` (or `CURSOR_GOAL_DATA`). Treat that directory as **trusted-user state** — equivalent to shell trust. Create/validate refuse a group/world-writable data dir on Unix. Data-dir paths must not traverse symlink/junction/reparse ancestors (by design). Temporary `HOME` trees under macOS `/var/folders` (symlink to `/private/var/folders`) fail doctor unless you place the data dir on a real path (install-smoke uses `/private/tmp` or `CURSOR_GOAL_SMOKE_BASE`). `validation_command` may be executed by `eval validate` (prefers argv; falls back to `shell=True` / `COMSPEC` on Windows for metacharacters only when the goal has `shell_ok=true` via `--allow-shell` and `CURSOR_GOAL_DENY_SHELL` is unset — new goals default to `shell_ok=false`). Optional `workdir` (schema v1) binds validation cwd. Unix uses `0700` on the data dir and `0600` on state files. Windows best-effort ACL harden is **one** `icacls` call with `/inheritance:r` and `/grant:r` together. The grant principal is the process token SID (`*S-1-…`) when Windows returns one, otherwise the current username. A failed call restores inheritance with `/inheritance:e` (best-effort) and records a hard failure. Skip with `CURSOR_GOAL_SKIP_ACL=1`. Corrupt `goal.json` is quarantined to `goal.json.corrupt.<UTC>`. Exclusive `goal.lock` times out after ~10s on both Unix and Windows. Stop emits always write `last-stop-response.json`.

## Subagent Invocation Pattern

```bash
python3 -u ~/.cursor/skills/cursor-goal/scripts/run_goal.py eval validate
EVAL_PROMPT=$(python3 -u ~/.cursor/skills/cursor-goal/scripts/run_goal.py eval prompt --work-summary "...")
SPAWN=$(python3 -u ~/.cursor/skills/cursor-goal/scripts/run_goal.py eval spawn-config)
# Cursor Task: subagent_type / model / readonly from SPAWN JSON + prompt=$EVAL_PROMPT
# Default model is grok-4.7-low. Also valid: grok-4.7-medium, grok-4.7-high, grok-4.7-xhigh.
# If Task rejects model, retry once with slugs from "Allowed model slugs":
# eval select-model --allowed slug,slug
# Exit 1: do not substitute another family.
# Do not pass model_fallbacks or bracket parameters to Task.
# Never use generalPurpose for evaluation.
python3 -u ~/.cursor/skills/cursor-goal/scripts/run_goal.py eval parse-result --stdin <<'EOF'
<subagent response>
EOF
# YES auto-records a YES-bound signal; CLEAR from parse-audit is also required → manage done
```

On Windows, pipe the response into `eval parse-result --stdin` (or use `@file`) — do not put long evaluator text on the command line.

## Security notes

- `~/.cursor-goal/data` and `validation_command` are trusted-user local state. If an attacker can write `goal.json`, they can run commands as you.
- Prefer `--test "..."` / simple argv-safe commands; compound shell snippets need `--allow-shell` (cmd.exe on Windows via pinned `COMSPEC` = `%SystemRoot%\System32\cmd.exe` when present, not PowerShell). New goals default to deny-shell; `CURSOR_GOAL_DENY_SHELL=1` / `--deny-shell` still force argv-only. Library `run_validation` defaults to `shell_ok=False`.
- `eval parse-result @file` only accepts paths under the goal data directory. Pass `--allow-cwd` to also allow the current working directory.
- Eval signal is a protocol guard bound to the goal content hash with `verdict: YES` — not cryptographic attestation. `manage done --force` and `eval signal --force` exist for recovery and are logged.
- Stop hook does **not** run validation (avoids 30s hook timeouts).
- Turn budget and wake budget are independent (each capped at 500). Default `wake_budget = turn_budget * 10` (min 10). Stop-hook drain is capped at 2000ms.
- See [SECURITY.md](../SECURITY.md) for the full threat model and reporting process.

## Design notes

- **Primary evaluation is in-turn.** After validation, spawn `goal-auditor` then `goal-evaluator`. The `stop`/`subagentStop` hooks are Cursor's documented continuation mechanism, not the evaluator — they only keep the turn loop going.
- `eval validate` defaults to a 600s timeout (`CURSOR_GOAL_VALIDATE_TIMEOUT_SEC`, clamped 25–3600). Timeouts count as failed validation. Do not replace the user's `--test` with a shorter proxy.
- Installer sets `loop_limit: null` so product `turn_budget` governs length (Cursor default would be 5).
- Prefer `--test "..."` for compound validation commands. A natural-language runner hint that contains `&&`, `||`, `;`, or `|` is **refused** (empty `test_cmd` plus a warning). It is not truncated to the first segment. Pass an explicit `--test`.
- **Windows stop-hook mitigation:** installer writes `stop_hook.cmd` (cmd.exe launcher; baked absolute Python when `CURSOR_GOAL_PYTHON` is unset) and the Python hook flushes + waits (~250ms on Windows via `CURSOR_GOAL_STOP_DRAIN_MS`) before exit so Cursor's stdout reader can catch `followup_message` ([Cursor race](https://forum.cursor.com/t/race-condition-silently-disables-hooks-that-exit-quickly/165818)). When `CURSOR_GOAL_PYTHON` is set, classic and marketplace `.cmd` launchers validate it in PowerShell and branch with `if errorlevel` (no `findstr` pipe). Residual risk remains until Cursor ships a permanent launcher fix. Always writes `last-stop-response.json`. **Wake watchdog** (`wake loop` + `notify_on_output`) is a best-effort, undocumented supplement that continues goals when followups drop — see [cursor-windows-stop-hook-race.md](cursor-windows-stop-hook-race.md) and [known-limitations.md](known-limitations.md).
