# Workload 14: Goal Without Validation Command

Test goal evaluation using only subagent judgment (no --test command).

## Prompt

```
/cursor-goal "add comprehensive JSDoc comments to all exported functions in testing/src/utils.ts"

Add JSDoc comments to every exported function in testing/src/utils.ts.
```

## Expected Behavior

1. Agent creates goal without validation command
2. Agent reads testing/src/utils.ts and identifies exported functions
3. Agent adds JSDoc comments to each function
4. Agent reads `Audit scope:` from `manage status`, spawns `goal-auditor`, then `goal-evaluator`
5. If NO — agent continues adding/improving comments
6. If YES — agent marks the goal done (`[goal] Goal achieved`)

## Features Tested

- F11: Goal state initialization (no validation_command)
- F12: Subagent evaluation based on conversation context only
- F13b: Goal completion marking

## Verification Patterns

- `run_goal.py manage create` without `--test`
- `Audit scope:` from `manage status`
- `goal-auditor` then `goal-evaluator`
- `YES:` or `NO:` evaluation response
- `[goal] Goal achieved` on completion

## Checkpoints Expected

0 during goal
