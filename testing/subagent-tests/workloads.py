"""
Workload definitions for subagent-based /cursor-goal testing.

Each workload defines:
  - id: unique identifier
  - prompt: the full prompt sent to the subagent
  - features: list of feature IDs expected to be triggered
  - setup: optional shell commands to run before the subagent
  - teardown: optional shell commands to run after
"""

from __future__ import annotations

import os
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SKILL_DIR = os.path.join(REPO_ROOT, ".cursor", "skills", "cursor-goal")
SCRIPTS_DIR = os.path.join(REPO_ROOT, "testing", "scripts")
RUN_GOAL = (
    f"{sys.executable} -u "
    f'"{os.path.join(SKILL_DIR, "scripts", "run_goal.py")}"'
)

GOAL_SKILL_PREAMBLE = f"""You have access to the /cursor-goal skill at {SKILL_DIR}.
Use the Python harness (not legacy bash scripts):

  {RUN_GOAL} <command> ...

IMPORTANT: You are testing the /cursor-goal skill. Follow its protocol exactly:
1. Parse the goal with: {RUN_GOAL} parse "<input>"
2. Create the goal with: {RUN_GOAL} manage create ... --no-native
   (this runner is a nested subagent; do not pass --native).
   Confirm manage status. `Audit scope:` is authoritative
   (`Audit scope: narrow` or `Audit scope: broad (confirm-pass required)`).
   `Native continuation: true` should be absent on this path.
3. Do the work
4. If validation configured: {RUN_GOAL} eval validate
5. Remaining-work audit before any evaluator:
   {RUN_GOAL} eval audit-spawn-config
   {RUN_GOAL} eval audit-prompt
   Spawn a readonly goal-auditor Task from that JSON (never generalPurpose).
   Parse with: {RUN_GOAL} eval parse-audit --stdin
   Those audit-* commands wake-check like eval validate (warning by default).
   You are already a subagent, so the auditor is at Cursor's depth-2 cap:
   it reads the tree itself and says so in EXPLORED: instead of spawning explore.
   Broad scope also needs eval audit-prompt --confirm and eval parse-audit --confirm.
6. On CLEAR, generate the evaluator prompt with: {RUN_GOAL} eval prompt
7. Resolve Task params with: {RUN_GOAL} eval spawn-config
8. Spawn a readonly evaluator Task using spawn-config JSON
   (subagent_type must be "goal-evaluator", never "generalPurpose")
9. Parse the evaluator result with: {RUN_GOAL} eval parse-result --stdin
10. If YES: {RUN_GOAL} manage done (requires CLEAR + YES). Expect `[goal] Goal achieved`.
11. If NO: continue working, then audit and re-evaluate
12. manage blocked "<reason>": exit 0 means status blocked;
    exit 1 with `Block recorded (N/3)` means still pursuing (not a usage error)

Return a summary of what you did and all shell commands you executed."""

WORKLOADS = [
    {
        "id": "W1-goal-with-test",
        "name": "Goal with validation test command",
        "features": [
            "F11",
            "F12",
            "F13a",
            "F13b",
            "F19",
            "F20",
            "F21",
            "F22",
            "F23",
            "F24",
        ],
        "prompt": f"""{GOAL_SKILL_PREAMBLE}

The user says:
/cursor-goal "fibonacci tests pass" --test "python -m pytest {SCRIPTS_DIR}/test_fibonacci.py -q" --budget 10

The test file {SCRIPTS_DIR}/test_fibonacci.py has failing tests. Fix the implementation in {SCRIPTS_DIR}/fibonacci.py until all tests pass.

Work in this directory: {SCRIPTS_DIR}""",
        "setup": f"""cp {SCRIPTS_DIR}/fibonacci.py {SCRIPTS_DIR}/fibonacci.py.bak 2>/dev/null || true""",
        "teardown": f"""cp {SCRIPTS_DIR}/fibonacci.py.bak {SCRIPTS_DIR}/fibonacci.py 2>/dev/null; rm -f {SCRIPTS_DIR}/fibonacci.py.bak; {RUN_GOAL} manage clear 2>/dev/null || true""",
    },
    {
        "id": "W2-natural-language-goal",
        "name": "Natural language goal condition",
        "features": ["F11", "F12", "F13b", "F15", "F19", "F20", "F22", "F23"],
        "prompt": f"""{GOAL_SKILL_PREAMBLE}

The user says:
/cursor-goal the todo_app.py search function is case-insensitive

The file {SCRIPTS_DIR}/todo_app.py has a search method that is currently case-sensitive.
Fix it to be case-insensitive (convert both query and title to lowercase before comparing).

Work in this directory: {SCRIPTS_DIR}""",
        "setup": f"""cp {SCRIPTS_DIR}/todo_app.py {SCRIPTS_DIR}/todo_app.py.bak 2>/dev/null || true""",
        "teardown": f"""cp {SCRIPTS_DIR}/todo_app.py.bak {SCRIPTS_DIR}/todo_app.py 2>/dev/null; rm -f {SCRIPTS_DIR}/todo_app.py.bak; {RUN_GOAL} manage clear 2>/dev/null || true""",
    },
    {
        "id": "W3-budget-parsing",
        "name": "Budget inline parsing",
        "features": ["F11", "F17", "F23"],
        "prompt": f"""{GOAL_SKILL_PREAMBLE}

The user says:
/cursor-goal fix the calculator divide function, stop after 5 turns

The file {SCRIPTS_DIR}/calculator.py divide function works fine already.
Just parse the goal, create it, check that the budget was set to 5, then clear the goal.
Report the goal.json contents after creation.

Work in this directory: {SCRIPTS_DIR}""",
        "teardown": f"""{RUN_GOAL} manage clear 2>/dev/null || true""",
    },
    {
        "id": "W4-goal-clear",
        "name": "Goal creation then clear",
        "features": ["F11", "F18", "F23"],
        "prompt": f"""{GOAL_SKILL_PREAMBLE}

The user says:
/cursor-goal implement a REST API with 20 endpoints

Create the goal, verify goal.json exists with the condition, then immediately:
/cursor-goal clear

Verify goal.json is removed. Report both states.

Work in this directory: {SCRIPTS_DIR}""",
        "teardown": f"""{RUN_GOAL} manage clear 2>/dev/null || true""",
    },
    {
        "id": "W5-no-test-goal",
        "name": "Goal without validation command",
        "features": ["F11", "F12", "F13b", "F19", "F20", "F21", "F22", "F23"],
        "prompt": f"""{GOAL_SKILL_PREAMBLE}

The user says:
/cursor-goal the calculator.py power function handles negative exponents correctly by returning a float

Read {SCRIPTS_DIR}/calculator.py. The power function already works correctly for negative exponents (a ** b handles this in Python). Evaluate the goal — it should pass immediately.

Work in this directory: {SCRIPTS_DIR}""",
        "teardown": f"""{RUN_GOAL} manage clear 2>/dev/null || true""",
    },
    {
        "id": "W6-evaluator-correctness",
        "name": "Evaluator structural correctness",
        "features": ["F19", "F20", "F21", "F24"],
        "prompt": f"""{GOAL_SKILL_PREAMBLE}

The user says:
/cursor-goal all calculator tests pass --test "python -m pytest {SCRIPTS_DIR}/test_calculator.py -q"

The calculator tests should already pass. Create the goal, run the test, audit (`goal-auditor` / `eval parse-audit`) until CLEAR, then evaluate.
When spawning the evaluator subagent, you MUST:
- Run {RUN_GOAL} eval spawn-config and use those Task params
- subagent_type must be goal-evaluator
- Set readonly: true
- Include the goal condition in the evaluator prompt via eval prompt

After evaluation, if YES: mark done. Report the full sequence of actions.

Work in this directory: {SCRIPTS_DIR}""",
        "teardown": f"""{RUN_GOAL} manage clear 2>/dev/null || true""",
    },
]
