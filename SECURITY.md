# Security Policy

## Supported versions

Security fixes are applied on the latest tagged release of [cursor-goal](https://github.com/tboy1337/cursor-goal) (`main` / current semver).

## Threat model

cursor-goal is a **single-user, trusted-local** Cursor IDE harness.

| Asset | Trust assumption |
|-------|------------------|
| `~/.cursor-goal/data/` (`goal.json`, eval signal, wake files) | Equivalent to shell trust for the interactive user |
| `validation_command` | May be executed by `eval validate` / agent Shell |
| Stop hook | Fail-open; never blocks Cursor on corrupt state; singleflight across dual marketplace entries |
| Eval YES signal | Protocol guard bound to goal content hash — **not** cryptographic attestation |

If another user or process can write your goal data directory, they can cause commands to run as you. Protect the directory (`0700` on Unix; Windows best-effort `icacls /inheritance:r` then grant current user full control). If inheritance strip succeeds but the grant fails, cursor-goal logs a loud error — verify you can still access the data directory.

## Hardening controls

- Prefer argv-safe `--test` commands. New goals default to `shell_ok=false`; pass `--allow-shell` to permit `shell=True` (`COMSPEC`/cmd on Windows) when argv-splitting fails. Library `run_validation` also defaults to `shell_ok=False` (fail closed). `--deny-shell` and `CURSOR_GOAL_DENY_SHELL=1` remain available.
- Create/validate/stop/wake **and every `eval` command except `help`** refuse insecure data directories: on Unix, symlink / wrong owner / group/world-writable (stop fails open to `{}`; wake arm/loop/tick refuse; eval refuses). On Windows, symlink / junction / reparse point (same refuse behavior). Symlink/reparse checks inspect the **unresolved** configured path (including ancestors) so `Path.resolve()` cannot bypass the trust boundary. Probe `OSError` fails closed (treat as insecure). Stop singleflight acquires only after the same insecure/ACL refuse gates. `manage status`, `wake status`, and `wake disarm` **refuse** an insecure data dir (they do not read `goal.json` through a symlink or junction). `manage doctor` reports the insecure path and skips lock, ACL, and wake probes.
- On Windows, create/validate/**stop/wake**/eval commands refuse when ACL harden was attempted and failed (doctor also hard-fails). Inheritance strip failure is a hard fail (path is not marked hardened). If inheritance was stripped and the grant fails, inheritance is restored (`icacls /inheritance:e`) best-effort before recording the failure. `CURSOR_GOAL_SKIP_ACL=1` is **test/emergency-only** after manually locking down the path.
- Exclusive `goal.lock` times out after ~10s (Unix and Windows). Fail-open stop continues are capped and counted against the turn budget.
- Corrupt `goal.json` is quarantined to `goal.json.corrupt.<UTC>`.
- Field length limits: updates reject oversized condition/validation; load clamps oversized strings (with warning) so stop fail-open is not tripped by length alone (`MAX_FIELD_CHARS`).
- Turn budget and wake budget are independent counters (schema v1; recreate goals after upgrades that change the schema).
- `manage done --force` and `eval signal --force` are recovery escapes and are logged; they are not attestation.
- Secret-ish tokens in validation commands **and validation output** / status reasons **and goal conditions** are redacted (heuristic; incomplete by design) on these surfaces: `manage status` / create conflict messages / logs, `manage doctor` goal summary, `eval prompt`, `eval validate` live stdout, stop live `followup_message` and wake tick/loop/budget prompts, and persisted validation output. Redaction covers `key=value` / `--flag value` / JSON `"key":"value"` forms for password/token/api-key/secret/authorization/client-secret/private-key names, `Bearer`/`Authorization: Basic` headers, AWS access-key IDs, JWTs, GitHub (`ghp_`/`gho_`/`ghu_`/`ghs_`/`ghr_`/`github_pat_`), OpenAI/Anthropic (`sk-`/`sk-proj-`/`sk-ant-`), Slack (`xox[baprs]-`), npm (`npm_`), GitLab (`glpat-`), Stripe live keys (`sk_live_` / `rk_live_`), Google API keys (`AIza`), and Hugging Face (`hf_`) token formats, `Authorization: Token` / `Authorization: Digest`, `X-Api-Key`, and `Cookie` / `Set-Cookie` headers, PEM-style `-----BEGIN … PRIVATE KEY-----` blocks (whole block replaced regardless of length) and truncated PEM (a BEGIN line with no matching END; the remainder is replaced), and `scheme://user:password@host` userinfo in credentialed URLs / connection strings (e.g. `postgres://`, `mongodb(+srv)://`, `redis://`, `DATABASE_URL`-style values) — this is a heuristic best-effort list, not an exhaustive secret scanner. Live stop/wake prompts keep a usable condition after scrubbing; `last-stop-response.json` strips condition payloads after `Goal:` / `toward:` markers for disk. Validation subprocesses receive a scrubbed environment (PATH/home/locale/`VIRTUAL_ENV`/Windows `APPDATA`/`LOCALAPPDATA`/common toolchain homes/`CURSOR_GOAL_*` — not ambient API keys, not privilege toggles `CURSOR_GOAL_SKIP_ACL` / `ALLOW_ANY_WORKDIR` / `ALLOW_DEAD_WAKE`, and not `PYTHONPATH`/`PYTHONHOME`/`NODE_PATH`/`NPM_CONFIG_USERCONFIG`/`MAVEN_OPTS`/`SBT_OPTS`). On Windows, shell mode pins `COMSPEC` to `%SystemRoot%\System32\cmd.exe` when that file exists. `CURSOR_GOAL_LOG_SECRETS=1` may log full commands at DEBUG.
- `last-stop-response.json` stores a redacted payload with private file mode when the OS allows. Optional durable logs: `CURSOR_GOAL_LOG_FILE=1` (sentinel → data-dir log) or an **absolute** custom path (relative paths are rejected, same policy as `CURSOR_GOAL_DATA`); symlink/reparse parents are refused before open. When set without `CURSOR_GOAL_LOG`, log level defaults to INFO.
- Stop insecure/ACL refuse emits `{}` (fail-open). Dual-hook singleflight lock miss exits silently (no stdout) so a loser cannot overwrite a real followup.
- Wake kill verifies process cmdline (Windows CIM / Unix `/proc` or `ps`) before signaling and requires a matching ownership token in `wake.pid`. Tokenless / plain-int `wake.pid` files are cleared without kill; if the PID is still alive the harness writes `wake.orphan` and `manage doctor` hard-fails until resolved. Ownership matching requires wake-loop identity (not bare `cursor-goal` / `run_goal.py` path substrings).
- When `CURSOR_GOAL_PYTHON` is set (marketplace/classic Windows `.cmd` launchers **and** Unix `wake_loop.sh`), it must be an absolute path to Python 3.11+. Classic and marketplace `.cmd` launchers reject `"` `&` `|` `<` `>` `^` `%` `!` `(` `)` `;` and CR/LF before the value is used as a command. The check runs in PowerShell; the value is not piped through `cmd.exe`.
- When `CURSOR_GOAL_DATA` is set, it must be an absolute path (same policy as `CURSOR_GOAL_HOME`).
- `--workdir` must not be a symlink/junction/reparse and, unless `CURSOR_GOAL_ALLOW_ANY_WORKDIR=1`, must stay under the create-time process cwd. `update_goal_fields(workdir=...)` re-checks with `assert_workdir_usable` (missing dir / symlink; not the create-time cwd jail). `eval validate` fails closed if a configured workdir is missing or insecure.
- `manage doctor` reports insecure dirs, Windows ACL harden failures (force re-harden each doctor run), orphan wake markers, stale baked Python in `.cmd` launchers, unsafe `CURSOR_GOAL_PYTHON` metacharacters, installed skill `VERSION` vs package version, PATH vs absolute Python, hook presence, classic+marketplace stacking (hard fail; scans `~/.cursor/plugins/cache/**` and `local/**`), wake health including ownership verification (with exact wake-loop command; hard fail while pursuing without live wake), fail-open continue counter, and shell mode. Installers exit non-zero when doctor hard-fails and **do not roll back** a completed file copy (the previous snapshot remains under `~/.cursor-goal/backups/`; hook-merge failure still rolls back). Classic Windows install hard-fails when data-dir ACL harden soft-fails.

## Reporting a vulnerability

Please report via [GitHub Security Advisories for tboy1337/cursor-goal](https://github.com/tboy1337/cursor-goal/security/advisories/new).

Include:

1. Affected version / commit
2. Reproduction steps
3. Impact (e.g. unexpected command execution, data disclosure)

Do not file public issues for unfixed vulnerabilities.

## Out of scope

- Multi-tenant / shared-host isolation
- Cursor IDE / Task / stop-hook platform bugs (report upstream when possible)
- Compromised Cursor session model or agent that already has Shell access
