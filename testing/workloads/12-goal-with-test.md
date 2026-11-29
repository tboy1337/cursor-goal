# Workload 12: Goal with Validation Command

Test the full /cursor-goal lifecycle with a validation command that transitions from failing to passing.

## Prompt

```
/cursor-goal "fibonacci tests pass" --test "python -m pytest testing/scripts/test_fibonacci.py -q" --budget 10

The test file testing/scripts/test_fibonacci.py has failing tests. Fix the implementation in testing/scripts/fibonacci.py until all tests pass.
```

## Expected Behavior

1. Agent parses /cursor-goal command and creates goal.json via run_goal.py manage
2. Agent reads the test file and implementation file
3. Agent runs the test command — sees failures
4. Agent fixes the implementation
5. Agent runs tests again — sees success
6. Agent reads `Audit scope:` from `manage status` (authoritative)
7. Agent spawns `goal-auditor`, then `eval parse-audit` (CLEAR)
8. Agent spawns readonly `goal-evaluator`; it returns `YES:`
9. Agent marks the goal achieved via `run_goal.py manage done` (`[goal] Goal achieved`)
10. Agent reports achievement and stops

## Features Tested

- F11: run_goal.py manage create → goal.json written with status "pursuing"
- F12: Subagent evaluation (expect NO then YES across iterations)
- F13: Stop hook auto-continuation if agent ends turn before achieving
- F13a: Validation command execution (--test "python -m pytest ...")
- F13b: Goal completion marking (run_goal.py manage done)

## Verification Patterns

- `[goal] Goal created` in output
- `run_goal.py manage create` called
- `Audit scope:` from `manage status`
- `goal-auditor` and `eval parse-audit` before `goal-evaluator`
- `YES:` or `NO:` in the evaluator response
- `[goal] Goal achieved` in output
- No AskQuestion during active goal pursuit

## Checkpoints Expected

0 (goal auto-continues, no durable-request checkpoints)

## Special Setup

1. Pre-seed `testing/scripts/fibonacci.py` with a broken implementation
2. `testing/scripts/test_fibonacci.py` has tests that exercise the function
