# Testing cursor-goal

This directory holds **manual / IDE-level** test material. Automated unit
tests live in [`tests/`](../tests) (`pytest tests -q`). The local ship gate is
[`scripts/verify.py`](../scripts/verify.py) (pytest plus format, lint, security,
coverage metrics, and smoke). Everything here is a supplement for
scenarios that need a real Cursor IDE session — hook delivery, multi-turn
continuation, and subagent `Task` behavior cannot be fully exercised by
`pytest` alone.

## Continuation protocol these tests assume

The current harness (package 5.1.12) continuation story is:

1. **Native CreateGoal / UpdateGoal when those tools exist.** `manage create --native` prints `Native continuation: true`. Wake and worker `stop` followups stay off. `--no-native` (or `CURSOR_GOAL_NATIVE=0`) keeps hooks + wake. `manage native-on` records native continuation after a create that omitted `--native`.
2. **`stop` hook (documented, primary when native is off).** Fires at the end of every agent turn; `followup_message` re-prompts the worker. Sequential dual hook entries (marketplace ships both a `cmd` and a `python3` entry) are deduped by `generation_id` so a turn is never double-charged.
3. **`subagentStop` hook, `matcher: "goal-evaluator"` and `matcher: "goal-auditor"` (documented; kept even when native is on).** Fires when that subagent completes; `followup_message` nudges the worker to run `eval parse-result` or `eval parse-audit` immediately. `manage done` still requires CLEAR + YES. `manage status` prints `Audit scope:`; that line decides narrow vs broad (confirm-pass).
4. **Wake watchdog (undocumented, best-effort supplement, hooks path only).** A background Shell loop using `notify_on_output`, only useful if you explicitly armed it (`wake arm` / `wake loop`). Cursor may reap idle background shells, so do not rely on wake alone. `eval validate`, `prompt`, `spawn-config`, `audit-prompt`, and `audit-spawn-config` warn rather than refuse when wake is dead (see `CURSOR_GOAL_REQUIRE_WAKE=1` in [docs/known-limitations.md](../docs/known-limitations.md) for the old hard refusal).

Completion workloads expect a `goal-auditor` CLEAR (`eval parse-audit`) before `goal-evaluator`, then the CLI line `[goal] Goal achieved`. Historical transcripts under `testing/samples/` still show the pre-v5 `goal-manage.sh` launcher; pattern checks keep those filenames.

When writing or updating a workload, verify native or hook-driven continuation before treating wake as a requirement. Most workloads should pass without ever arming wake. Budget-exhaustion workloads must use `--no-native` when CreateGoal is available, because native budgets are advisory.

## Layout

| Path | Purpose |
|------|---------|
| [`workloads/`](workloads) | Manual regression scripts: paste the `## Prompt` into Cursor, follow `## Expected Behavior`, confirm `## Verification Patterns` appear in the transcript. |
| [`subagent-tests/`](subagent-tests) | Automated `Task`-subagent runner for the subset of features (`F11`–`F24`, see its README) that can be checked in a single-turn subagent without full multi-turn Cursor infrastructure. |
| [`samples/`](samples) | Optional captured transcripts (`.jsonl`/`.txt`) for regex/structured pattern verification against past runs; not the primary pack. |
| [`scripts/`](scripts) | Fixture source files (intentionally broken/incomplete) that workloads point `--test` at, e.g. `fibonacci.py` + `test_fibonacci.py`. |
| [`src/utils.ts`](src) | TypeScript fixture for refactor/lint-style workloads. |

## Running

Automated subagent checks:

```bash
cd testing/subagent-tests
python3 run-subagent-tests.py
```

Pattern checks against captured transcripts (if any are present in
`testing/samples/`). This is **not** pytest and **not** the ship gate
(`python3 scripts/verify.py` or Windows `py -3 scripts/verify.py`):

```bash
# from the repository root
./scripts/run-tests.sh
# or: cd testing && ../scripts/run-tests.sh
# or a single sample:
python3 testing/scripts/patterns.py testing/samples/goal-en-subtitle-fix.txt goal-en-subtitle-fix.txt
```

Manual workload (in Cursor): open a workload file under `workloads/`, paste
its `## Prompt` block into a fresh `/cursor-goal` session, and check off
`## Verification Patterns` against the transcript. Captured transcripts
already in `testing/samples/` are `goal-en-subtitle-fix.txt`,
`goal-en-subtitle-fix.jsonl`, `goal-video-production.txt`,
`goal-video-production-full.jsonl`, `goal-website-cards.jsonl`, and
`goal-website-figures.txt` (see [`samples/README.md`](samples/README.md)).

## Adding a new workload

1. Add `testing/workloads/NN-goal-<name>.md` following the structure of an
   existing workload (`## Prompt`, `## Expected Behavior`,
   `## Features Tested`, `## Verification Patterns`, `## Checkpoints
   Expected`, `## Special Setup` if fixtures are needed).
2. If it needs new fixture files, add them under `testing/scripts/` (or
   `testing/src/` for TypeScript) and reference them by relative path from
   the repo root in `--test`.
3. If the workload exercises a feature not yet in the `F##` numbering used
   across `subagent-tests/README.md` / `samples/README.md` / other
   workloads, allocate the next free `F##` id and use it consistently.
