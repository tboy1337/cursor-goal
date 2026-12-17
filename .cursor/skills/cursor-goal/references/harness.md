# Harness commands

Use the runner invocation printed by `manage harness-cmd` when it is available. The blocks below are the classic and marketplace fallbacks.

## Platform invocations

**Unix / macOS / WSL (classic):**

```bash
python3 -u ~/.cursor/skills/cursor-goal/scripts/run_goal.py <command> ...
```

**Windows (PowerShell / Cursor Shell, classic):**

```powershell
py -3 -u "$env:USERPROFILE\.cursor\skills\cursor-goal\scripts\run_goal.py" <command> ...
```

**Marketplace — Unix / macOS / WSL** (when `CURSOR_PLUGIN_ROOT` is set):

```bash
python3 -u "$CURSOR_PLUGIN_ROOT/skills/cursor-goal/scripts/run_goal.py" <command> ...
```

**Marketplace — Windows PowerShell** (when `$env:CURSOR_PLUGIN_ROOT` is set):

```powershell
# Prefer absolute interpreter: $env:CURSOR_GOAL_PYTHON or py -3
py -3 -u "$env:CURSOR_PLUGIN_ROOT\skills\cursor-goal\scripts\run_goal.py" <command> ...
```

## Parse

When the user says `/cursor-goal`, parse then act. Do **not** evaluate shell strings from the parser output.

**Unix / macOS / WSL:**

```bash
PARSE=$(python3 -u ~/.cursor/skills/cursor-goal/scripts/run_goal.py parse "<raw user input after /cursor-goal>")
```

**Windows (PowerShell):**

```powershell
$PARSE = py -3 -u "$env:USERPROFILE\.cursor\skills\cursor-goal\scripts\run_goal.py" parse '<raw user input after /cursor-goal>'
```

Use PowerShell single quotes for the raw input. Double quotes end at the next `"`, so `--test "npm test"` inside a double-quoted argument is split and only `npm` is stored.

`$PARSE` / `PARSE` is JSON, e.g.:

```json
{"subcommand":null,"action":"create","condition":"all tests pass","test_cmd":"npm test","budget":20}
```

Create may also include optional fields extracted from flags (omit when unset):

```json
{"subcommand":null,"action":"create","condition":"compound check","test_cmd":"npm test && npm run lint","budget":20,"allow_shell":true,"wake_budget":50,"workdir":"/tmp/proj","force":true}
```

or a subcommand:

```json
{"subcommand":"status","action":"status","condition":null,"test_cmd":null,"budget":null}
```

## Spawn config

Always resolve Task params from the harness.

**Unix:**

```bash
SPAWN=$(python3 -u ~/.cursor/skills/cursor-goal/scripts/run_goal.py eval spawn-config)
```

**Windows:**

```powershell
$SPAWN = py -3 -u "$env:USERPROFILE\.cursor\skills\cursor-goal\scripts\run_goal.py" eval spawn-config
```

Example: `{"subagent_type":"goal-evaluator","model":"grok-4.7-low","model_fallbacks":["grok-4.7-low","grok-4.7-medium","grok-4.7-high","grok-4.7-xhigh"],"readonly":true}`

Pass `subagent_type`, `model`, and `readonly` to Task. Those four slugs are Grok 4.7 at standard speed, from low effort through extra high. An explicit `*-fast` slug from spawn-config is passed on the first call. Do not invent one, and do not pass a bracket form. If Task rejects `model`, copy the slugs under `Allowed model slugs` into `eval select-model --allowed slug,slug` and retry once. For a Grok request that command keeps the requested slug when it is allowed, otherwise walks `model_fallbacks`, then the `*-fast` slugs, then `inherit`. Exit 1 means the explicit non-Grok override is unavailable; do not substitute another family.

Auditor spawn is `eval audit-spawn-config` (same shell, different subcommand).

## Evaluator model

`CURSOR_GOAL_EVAL_MODEL` must be `inherit` or a real Cursor model ID — `fast` is **not** a valid value (it is only a bracket option on a real model, e.g. `composer-2.5[fast=false]`); a legacy `fast` override is rejected: `eval spawn-config` falls back to `grok-4.7-low`, and `manage doctor` exits 1 until `CURSOR_GOAL_EVAL_MODEL` is unset or set to `inherit` or a real model ID. On legacy request-based Cursor plans without Max Mode, Task subagents may still run on a Cursor-selected model regardless of the requested `model` — spawn-config reflects the *requested* model, not a runtime guarantee.
