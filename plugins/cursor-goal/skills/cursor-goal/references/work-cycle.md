# Audit and evaluate

Read this before the first remaining-work audit or evaluator spawn while a goal is `pursuing`. Use the runner invocation from `manage harness-cmd`. Examples below use the classic install path.

## Remaining-work audit via Subagent

Before the first YES attempt, **and again after every implemented batch**, spawn a **new** remaining-work auditor Task. Never evaluate or `manage done` on a CLEAR recorded before those edits. Capture audit spawn-config and prompt (no `--work-summary`):

**Windows (PowerShell):**

```powershell
$AUDIT_SPAWN = py -3 -u "$env:USERPROFILE\.cursor\skills\cursor-goal\scripts\run_goal.py" eval audit-spawn-config
$AUDIT_PROMPT = py -3 -u "$env:USERPROFILE\.cursor\skills\cursor-goal\scripts\run_goal.py" eval audit-prompt
```

Spawn **Task** with `subagent_type`, `model`, and `readonly` from that JSON (`goal-auditor`, `inherit`, readonly), `prompt` set to the audit prompt text.

Parse with `eval parse-audit --stdin` (same stdin/`@file` rules as parse-result).

**If REMAINING** (exit 1): implement that punch list; do not spawn `goal-evaluator` yet.

**If CLEAR** (exit 0) and `manage status` prints `Audit scope: narrow`: proceed to evaluation below. `manage done` rejects without this CLEAR signal.

**If CLEAR** and `manage status` prints `Audit scope: broad (confirm-pass required)`: spawn a **new** `goal-auditor` using `eval audit-prompt --confirm` (CONFIRM-PASS). Parse with `eval parse-audit --confirm --stdin`. Copy-pasting the primary CLEAR is rejected. `manage done` rejects without both primary and confirm-pass CLEARs on the current tree. The harness also rejects a broad CLEAR that lacks an `EXPLORED:` block citing at least six existing files in more than one directory.

For broad scope, the worker itself must spawn parallel `explore` Tasks (`thoroughness: very thorough`) covering tree, CI/installers, schema/docs vs runtime, fail-open/path confinement, and tests **before** the first auditor spawn for that batch, when nesting depth allows. Do not pass those notes into the auditor (still no work summary). Cursor caps subagent nesting at depth 2. If you are already a subagent, do not expect the auditor to spawn `explore`; it reads the tree itself and records that in `EXPLORED:`.

## Evaluation via Subagent

When a validation command is configured, run `eval validate` **this turn** first. If it has not been run, the evaluator prompt instructs the checker to answer NO — do not skip validate and hope.

Then generate the prompt and spawn config with the runner from `manage harness-cmd`, and spawn **Task** with `subagent_type`, `model`, and `readonly` from the spawn-config JSON, plus `prompt` set to the eval prompt text. The default model is `grok-4.7-low`. Pass an explicit `*-fast` slug from spawn-config on the first call. `model_fallbacks` lists the standard Grok 4.7 efforts from low through extra high. If Task rejects `model`, copy the slugs under `Allowed model slugs` into `eval select-model --allowed slug,slug` and retry once with the printed slug. If that command exits 1, do not substitute another family. Do not pass bracket parameters.

Parse the result. **Prefer `--stdin` (especially on Windows)** so long evaluator text never hits argv length limits:

**Unix:**

```bash
python3 -u ~/.cursor/skills/cursor-goal/scripts/run_goal.py eval parse-result --stdin <<'EOF'
<subagent response>
EOF
```

**Windows (PowerShell):**

```powershell
@'
<subagent response>
'@ | py -3 -u "$env:USERPROFILE\.cursor\skills\cursor-goal\scripts\run_goal.py" eval parse-result --stdin
```

Alternatively: `eval parse-result @path\to\file.txt` or (short output only) `eval parse-result "YES: …"`. `@file` paths must resolve under the goal data directory unless `--allow-cwd` is also passed, which additionally permits paths under the current working directory.

On YES: automatically records a YES-bound evaluator signal (exit 0). On NO/UNCLEAR: exit 1.

**If YES** (exit 0): run `manage done` (also requires a CLEAR audit signal this cycle; broad scope also requires confirm-pass CLEAR). If `manage status` shows `Native continuation: true`, then `UpdateGoal` complete.

**If NO** (exit 1): read REASON, continue working, audit again after more progress.

`eval signal` is only for recovery (`eval signal --force` after a YES parse if the signal file was cleared). Prefer `parse-result` auto-signal. `--force` is not cryptographic attestation.

## When to Evaluate

Evaluate after validation results, logical units of work, or changes that could satisfy the condition. Do not evaluate after every single file edit or after read-only exploration.

**While `status` is `pursuing`, do not end the turn idle.** Either mark the goal done (`manage done` after CLEAR + YES) or finish an audit/evaluate cycle (REMAINING or NO) and start the next concrete action in the same turn. Do not stop mid-goal waiting for the stop hook to wake you. Never tell the user the goal is complete unless `manage status` shows `achieved`.
