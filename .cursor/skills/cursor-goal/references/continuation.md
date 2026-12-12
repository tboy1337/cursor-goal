# Continuation hooks

Documented primary safety net unless native continuation is on.

When **native continuation is on**, the worker `stop` hook emits no `followup_message` (CreateGoal owns keep-going). **`subagentStop` still fires** for `goal-evaluator` and `goal-auditor`.

When native continuation is **off**, two Cursor-documented hooks (`https://cursor.com/docs/hooks.md`), both wired to `scripts/stop_hook.py` (Windows: `scripts/stop_hook.cmd`), keep the turn loop going:

- **`stop`** fires when your turn ends. If the goal is still `pursuing`, it returns a `followup_message` that auto-continues you.
- **`subagentStop`** (`matcher: "goal-evaluator"` and `matcher: "goal-auditor"`) fires the instant that subagent finishes, independent of when your own turn ends. Evaluator: run `eval parse-result`. Auditor: run `eval parse-audit`. It never calls `manage done` itself.

**Do not rely on either hook as the evaluator itself.** In-turn subagent evaluation decides YES/NO; these hooks only keep turns flowing. On Windows the installer uses a `.cmd` launcher plus a stdout drain delay to mitigate Cursor's capture race; if a followup still drops, the wake watchdog is a best-effort supplement. Every `stop` emit writes `~/.cursor-goal/data/last-stop-response.json` (`ts`, `pid`, `payload`); every `subagentStop` emit writes `~/.cursor-goal/data/last-subagent-stop-response.json`.

When you see a `[GOAL]` prefix, resume working toward the condition immediately.
