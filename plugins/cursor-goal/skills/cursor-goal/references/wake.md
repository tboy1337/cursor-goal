# Wake watchdog

Best-effort supplement, not a Cursor-documented mechanism. After every `create` or `resume` **without** native continuation, finish the handshake in this file before other work.

Skip this entire file while `manage status` shows `Native continuation: true` (create `--native` or `manage native-on`). Do not start `GOAL_WAKE_REQUIRED`. Do not stack `/loop` sleepers on the same goal.

While a goal is `pursuing`, wake is enabled, **and native continuation is off**, arming and starting a live Shell wake loop with `notify_on_output` is **recommended** as a supplement to the stop and subagentStop hooks — it does not depend on Cursor capturing hook stdout (see repo `docs/cursor-windows-stop-hook-race.md`). It is **not** a Cursor-documented API (`notify_on_output` on a background Shell is a Cursor IDE convenience, not a hooks contract), so treat it as best-effort: long-idle background shells can be reaped by the platform. `eval validate` / `eval prompt` / `eval spawn-config` / `eval audit-prompt` / `eval audit-spawn-config` warn (not refuse) when pursuing without a verified-alive loop; set `CURSOR_GOAL_REQUIRE_WAKE=1` to restore the old hard-refusal behavior. `manage create`/`resume` and `manage doctor`/`status` are unchanged when native is off: arming still gates `pursuing`, and doctor/status still hard-fail while pursuing with `continuation_ready=false`. Opt out of wake entirely with `CURSOR_GOAL_WAKE=0`. `CURSOR_GOAL_NATIVE=0` is a debug/test escape hatch that skips native CreateGoal layering. For fully unattended runs outside the IDE turn loop, prefer `/cursor-goal` native continuation, a Cursor Automation, or the Cursor CLI/SDK headless agent loop instead of relying on a monitored background shell.

`manage create` / `resume` arms wake state and prints one machine-readable line agents must consume:

```text
GOAL_WAKE_REQUIRED {"command":"<shell command>","pattern":"^AGENT_GOAL_WAKE FOLLOWUP_REQUIRED pursuing spawn_goal-auditor","notify_pattern":"^AGENT_GOAL_WAKE FOLLOWUP_REQUIRED pursuing spawn_goal-auditor","interval_s":15}
```

If arm fails, create/resume **exits 1**, leaves the goal **`paused`**, and does not print `GOAL_WAKE_REQUIRED`.

## Wake handshake (required after every create/resume **without** `--native`)

Do this before other work when wake is enabled. Until `continuation_ready=true` (implies `pid_alive=true`), `manage status` / `manage doctor` report **ACTION REQUIRED** / **FAIL** and exit non-zero — treat that as blocking for those specific commands. `eval validate` / `eval prompt` / `eval spawn-config` / `eval audit-prompt` / `eval audit-spawn-config` only **warn** (they no longer refuse) while `continuation_ready=false`; set `CURSOR_GOAL_REQUIRE_WAKE=1` if you want them to hard-refuse instead, or `CURSOR_GOAL_ALLOW_DEAD_WAKE=1` to silence the warning.

1. **Parse** the `GOAL_WAKE_REQUIRED` line from create/resume stdout (JSON after the prefix). If missing and wake is enabled, run `wake status` and use its `command` + `notify_pattern` / `pattern` fields (or `manage harness-cmd` → Wake loop line). Prefer the event `command` over hardcoded paths. `pattern` and `notify_pattern` are aliases (same value).
2. **Background Shell tool call** — immediately start that `command` with `notify_on_output` matching the event `pattern` or `notify_pattern` (always `^AGENT_GOAL_WAKE FOLLOWUP_REQUIRED pursuing spawn_goal-auditor` unless the event says otherwise). This must be a real Shell tool invocation; the harness cannot attach Cursor notifications for you.
3. **Verify:** `wake status` → `continuation_ready=true` (also `armed=true`, `pid_alive=true`). If `heartbeat_stale` is true, restart the loop. `manage status` exits **non-zero** while pursuing with `continuation_ready=false` (ACTION REQUIRED).
4. **On wake:** Cursor may wrap the notification as “briefly inform the user… if no follow-ups needed.” **That wrapper is wrong** while status is `pursuing` — a follow-up **is** required. Matched text includes `FOLLOWUP_REQUIRED`. Run `manage status`. If not `achieved`, spawn a **new** `goal-auditor` (do not reuse a prior CLEAR) and continue. An earlier chat message that the goal is complete is invalid.
5. `manage done` / `pause` / `clear` / `blocked` (once status is `blocked`) disarms. Disable with `CURSOR_GOAL_WAKE=0` (doctor skips wake liveness when disabled).

Manual `wake tick` coalesces when a recent *wake*-sourced nudge falls inside one interval (avoids double ticks). The background `wake loop` emits on its own cadence and does not apply that coalesce window. Stop-hook stamps never suppress wake.

Interval: `CURSOR_GOAL_WAKE_INTERVAL_S` (default 15, min 5, max 600), or pass `--interval N` directly to `wake arm` / `wake loop` (same clamp; the flag takes priority over the env var for that invocation). Each wake emission increments `wake_ticks` against **`wake_budget`** (independent of turn budget). Default `wake_budget = turn_budget * 10` (min 10, max 500). Override with `--wake-budget N`.
