# uninstall-goal.ps1 — Remove /cursor-goal install artifacts from Cursor user config
#
# Usage:
#   powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\uninstall-goal.ps1
#   powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\uninstall-goal.ps1 -PurgeData

[CmdletBinding()]
param(
    [switch]$PurgeData
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$script:HookMarker = "cursor_goal_stop_hook"
$script:AgentProvenanceMarker = "cursor-goal:managed-agent"

function Test-GoalManagedAgentFile {
    [CmdletBinding()]
    [OutputType([bool])]
    param(
        [Parameter(Mandatory = $true)][string]$Path
    )
    if (-not (Test-Path -LiteralPath $Path)) {
        return $false
    }
    try {
        $content = Get-Content -LiteralPath $Path -Raw -ErrorAction Stop
    }
    catch {
        # Unreadable file: do not claim provenance we cannot verify.
        return $false
    }
    return $content -like "*${script:AgentProvenanceMarker}*"
}

function New-GoalUninstallHelperPath {
    [CmdletBinding(SupportsShouldProcess = $true)]
    [OutputType([string])]
    param(
        [Parameter(Mandatory = $true)][string]$HomeDir,
        [Parameter(Mandatory = $true)][string]$Prefix
    )
    $tmpDir = Join-Path $HomeDir ".cursor-goal\tmp"
    if ($PSCmdlet.ShouldProcess($tmpDir, "Create uninstall helper directory")) {
        # New-Item -LiteralPath does not exist on Windows PowerShell 5.1.
        [void][System.IO.Directory]::CreateDirectory($tmpDir)
    }
    return (Join-Path $tmpDir ($Prefix + [guid]::NewGuid().ToString('N') + ".py"))
}

function Write-UninstallUtf8NoBom {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$Content
    )
    $utf8 = New-Object System.Text.UTF8Encoding $false
    [System.IO.File]::WriteAllText($Path, $Content, $utf8)
}

function Find-GoalUninstallPython {
    <#
    .SYNOPSIS
    Return py -3, python, or python3 when that interpreter is Python 3.11+.
    #>
    [CmdletBinding()]
    [OutputType([hashtable])]
    param()
    $candidates = @(
        @{ File = "py"; Args = @("-3") },
        @{ File = "python"; Args = @() },
        @{ File = "python3"; Args = @() }
    )
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        foreach ($candidate in $candidates) {
            if (-not (Get-Command $candidate.File -ErrorAction SilentlyContinue)) { continue }
            $probe = @($candidate.Args) + @(
                "-c",
                "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)"
            )
            & $candidate.File @probe 2>$null | Out-Null
            if ($LASTEXITCODE -eq 0) {
                return @{ File = [string]$candidate.File; Args = @($candidate.Args) }
            }
        }
    }
    finally {
        $ErrorActionPreference = $prevEap
    }
    return $null
}

function Remove-GoalUninstallTemp {
    <#
    .SYNOPSIS
    Remove helper scripts staged under ~/.cursor-goal/tmp.
    #>
    [CmdletBinding(SupportsShouldProcess = $true)]
    param([Parameter(Mandatory = $true)][string]$HomeDir)
    $tmpRoot = Join-Path $HomeDir ".cursor-goal\tmp"
    if (-not (Test-Path -LiteralPath $tmpRoot)) { return }
    if ($PSCmdlet.ShouldProcess($tmpRoot, "Remove uninstall helper directory")) {
        Remove-Item -LiteralPath $tmpRoot -Recurse -Force -ErrorAction SilentlyContinue
        Write-Host "[uninstall-goal] Removed $tmpRoot"
    }
}

function Select-GoalStopHooksRemaining {
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory = $true)]$Data,
        [Parameter(Mandatory = $true)][string]$Marker
    )
    $hasHooks = $null -ne ($Data.PSObject.Properties['hooks']) -and $null -ne $Data.hooks
    $hasStop = $hasHooks -and ($null -ne ($Data.hooks.PSObject.Properties['stop'])) -and $null -ne $Data.hooks.stop
    if ($hasStop) {
        $filtered = @()
        foreach ($item in @($Data.hooks.stop)) {
            $itemMarker = $null
            if ($null -ne ($item.PSObject.Properties['_cursor_goal'])) {
                $itemMarker = $item._cursor_goal
            }
            if ($itemMarker -ne $Marker) {
                $filtered += $item
            }
        }
        $Data.hooks.stop = $filtered
    }
    return $Data
}

function Invoke-GoalUninstall {
    [CmdletBinding()]
    [OutputType([int])]
    param(
        [string]$HomeDir = $HOME,
        [switch]$PurgeData
    )

    $installDir = Join-Path $HomeDir ".cursor\skills\cursor-goal"
    $legacyInstallDir = Join-Path $HomeDir ".cursor\skills\goal"
    $agentsDir = Join-Path $HomeDir ".cursor\agents"
    $hooksFile = Join-Path $HomeDir ".cursor\hooks.json"

    $pkgRoot = $null
    if (Test-Path -LiteralPath (Join-Path $installDir "cursor_goal")) {
        $pkgRoot = $installDir
    }
    elseif (Test-Path -LiteralPath (Join-Path $legacyInstallDir "cursor_goal")) {
        $pkgRoot = $legacyInstallDir
    }

    if (Test-Path -LiteralPath $hooksFile) {
        $pkgDir = $null
        if ($pkgRoot) {
            $pkgDir = Join-Path $pkgRoot "cursor_goal"
        }
        $cleaned = $false
        if ($pkgDir -and (Test-Path -LiteralPath $pkgDir)) {
            $foundPy = Find-GoalUninstallPython
            if ($foundPy) {
                $py = $foundPy.File
                $pyArgs = @($foundPy.Args)
                $tmpPy = New-GoalUninstallHelperPath -HomeDir $HomeDir -Prefix "cg-unhooks-"
                $script = @'
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from cursor_goal.hooks_config import remove_hooks_at_path
remove_hooks_at_path(Path(sys.argv[2]))
print("hooks cleaned")
'@
                try {
                    Write-UninstallUtf8NoBom -Path $tmpPy -Content $script
                    # With $ErrorActionPreference = 'Stop' (set at the top of this
                    # script), merging stderr via 2>&1 throws a terminating
                    # exception before $LASTEXITCODE can be read below. Locally
                    # downgrade to 'Continue' so stderr flows through as plain text.
                    $prevEap = $ErrorActionPreference
                    $ErrorActionPreference = 'Continue'
                    try {
                        $null = & $py @($pyArgs + @($tmpPy, $pkgRoot, $hooksFile)) 2>&1
                    }
                    finally {
                        $ErrorActionPreference = $prevEap
                    }
                    if ($LASTEXITCODE -eq 0) { $cleaned = $true }
                }
                finally {
                    Remove-Item -LiteralPath $tmpPy -Force -ErrorAction SilentlyContinue
                }
            }
        }
        if (-not $cleaned) {
            # Package unavailable — still prefer Python JSON rewrite over ConvertTo-Json.
            $foundPy = Find-GoalUninstallPython
            if ($foundPy) {
                $py = $foundPy.File
                $pyArgs = @($foundPy.Args)
                $tmpPy = New-GoalUninstallHelperPath -HomeDir $HomeDir -Prefix "cg-unhooks2-"
                $script = @'
import json
import os
import secrets
import sys
from pathlib import Path

path = Path(sys.argv[1])
data = json.loads(path.read_text(encoding="utf-8-sig"))
hooks = data.get("hooks") or {}

def is_goal_hook(item, marker):
    if not isinstance(item, dict):
        return False
    return item.get("_cursor_goal") == marker

for event, marker in (
    ("stop", "cursor_goal_stop_hook"),
    ("subagentStop", "cursor_goal_subagent_stop_hook"),
    ("subagentStop", "cursor_goal_subagent_audit_stop_hook"),
):
    entries = hooks.get(event) or []
    hooks[event] = [item for item in entries if not is_goal_hook(item, marker)]
data["hooks"] = hooks
tmp = path.with_name(f"{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
tmp.replace(path)
print("hooks cleaned")
'@
                try {
                    Write-UninstallUtf8NoBom -Path $tmpPy -Content $script
                    # See the comment on the first 2>&1 block in this function:
                    # under $ErrorActionPreference = 'Stop' it throws before
                    # $LASTEXITCODE can be read.
                    $prevEap = $ErrorActionPreference
                    $ErrorActionPreference = 'Continue'
                    try {
                        $null = & $py @($pyArgs + @($tmpPy, $hooksFile)) 2>&1
                    }
                    finally {
                        $ErrorActionPreference = $prevEap
                    }
                    if ($LASTEXITCODE -eq 0) { $cleaned = $true }
                }
                finally {
                    Remove-Item -LiteralPath $tmpPy -Force -ErrorAction SilentlyContinue
                }
            }
        }
        if (-not $cleaned) {
            Write-Host "[uninstall-goal] ACTION REQUIRED: could not clean stop hooks from:"
            Write-Host "  $hooksFile"
            Write-Host "  Leaving skill tree in place so hooks do not point at deleted files."
            Write-Host "  Remove cursor-goal stop hook entries manually, then re-run uninstall."
            Remove-GoalUninstallTemp -HomeDir $HomeDir
            return 1
        }
        else {
            Write-Host "[uninstall-goal] Removed stop hook entries from hooks.json"
        }
    }

    # Best-effort wake disarm before deleting the skill tree.
    $runGoal = $null
    foreach ($candidate in @(
            (Join-Path $installDir "scripts\run_goal.py"),
            (Join-Path $legacyInstallDir "scripts\run_goal.py")
        )) {
        if (Test-Path -LiteralPath $candidate) {
            $runGoal = $candidate
            break
        }
    }
    if ($runGoal) {
        $foundPy = Find-GoalUninstallPython
        if ($foundPy) {
            $py = $foundPy.File
            $pyArgs = @($foundPy.Args)
            try {
                $prevEap = $ErrorActionPreference
                $ErrorActionPreference = 'Continue'
                try {
                    $null = & $py @($pyArgs + @("-u", $runGoal, "wake", "disarm")) 2>&1
                }
                finally {
                    $ErrorActionPreference = $prevEap
                }
                if ($LASTEXITCODE -eq 0) {
                    Write-Host "[uninstall-goal] Disarmed wake watchdog"
                }
                else {
                    Write-Host "[uninstall-goal] Warning: wake disarm failed (continuing uninstall)"
                }
            }
            catch {
                Write-Host "[uninstall-goal] Warning: wake disarm failed (continuing uninstall)"
            }
        }
    }

    Write-Host "[uninstall-goal] Removing skill at $installDir"
    if (Test-Path -LiteralPath $installDir) { Remove-Item -LiteralPath $installDir -Recurse -Force }
    if (Test-Path -LiteralPath $legacyInstallDir) {
        Write-Host "[uninstall-goal] Removing legacy skill at $legacyInstallDir"
        Remove-Item -LiteralPath $legacyInstallDir -Recurse -Force
    }

    # Clean installer backup debris (in-root bak folders + ~/.cursor-goal/backups).
    $skillsParent = Join-Path $HomeDir ".cursor\skills"
    if (Test-Path -LiteralPath $skillsParent) {
        Get-ChildItem -LiteralPath $skillsParent -Directory -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -like 'goal.bak.*' -or $_.Name -like 'cursor-goal.bak.*' } |
            ForEach-Object {
                Remove-Item -Recurse -Force -LiteralPath $_.FullName -ErrorAction SilentlyContinue
                Write-Host ("[uninstall-goal] Removed backup {0}" -f $_.FullName)
            }
    }
    $backupRoot = Join-Path $HomeDir ".cursor-goal\backups"
    if (Test-Path -LiteralPath $backupRoot) {
        Remove-Item -Recurse -Force -LiteralPath $backupRoot -ErrorAction SilentlyContinue
        Write-Host "[uninstall-goal] Removed $backupRoot"
    }
    if (Test-Path -LiteralPath $agentsDir) {
        Get-ChildItem -LiteralPath $agentsDir -File -Filter "goalKeeper.md.bak.*" -ErrorAction SilentlyContinue |
            ForEach-Object { Remove-Item -Force -LiteralPath $_.FullName -ErrorAction SilentlyContinue }
        Get-ChildItem -LiteralPath $agentsDir -File -Filter "goal-evaluator.md.bak.*" -ErrorAction SilentlyContinue |
            ForEach-Object { Remove-Item -Force -LiteralPath $_.FullName -ErrorAction SilentlyContinue }
        Get-ChildItem -LiteralPath $agentsDir -File -Filter "goal-auditor.md.bak.*" -ErrorAction SilentlyContinue |
            ForEach-Object { Remove-Item -Force -LiteralPath $_.FullName -ErrorAction SilentlyContinue }
    }
    $hooksParent = Split-Path -Parent $hooksFile
    $hooksName = Split-Path -Leaf $hooksFile
    if (Test-Path -LiteralPath $hooksParent) {
        Get-ChildItem -LiteralPath $hooksParent -File -Filter "$hooksName.bak.*" -ErrorAction SilentlyContinue |
            ForEach-Object {
                Remove-Item -Force -LiteralPath $_.FullName -ErrorAction SilentlyContinue
                Write-Host ("[uninstall-goal] Removed backup {0}" -f $_.FullName)
            }
    }

    # Only remove agent files this project actually installed (provenance
    # marker present) — never blow away a hand-authored file with the same
    # name that the user deliberately created or edited.
    $agent = Join-Path $agentsDir "goalKeeper.md"
    if (Test-Path -LiteralPath $agent) {
        if (Test-GoalManagedAgentFile -Path $agent) {
            Remove-Item -Force -LiteralPath $agent
            Write-Host "[uninstall-goal] Removed $agent"
        }
        else {
            Write-Host "[uninstall-goal] Left $agent in place (missing cursor-goal provenance marker; looks hand-edited or foreign)"
        }
    }
    $evaluator = Join-Path $agentsDir "goal-evaluator.md"
    if (Test-Path -LiteralPath $evaluator) {
        if (Test-GoalManagedAgentFile -Path $evaluator) {
            Remove-Item -Force -LiteralPath $evaluator
            Write-Host "[uninstall-goal] Removed $evaluator"
        }
        else {
            Write-Host "[uninstall-goal] Left $evaluator in place (missing cursor-goal provenance marker; looks hand-edited or foreign)"
        }
    }
    $auditor = Join-Path $agentsDir "goal-auditor.md"
    if (Test-Path -LiteralPath $auditor) {
        if (Test-GoalManagedAgentFile -Path $auditor) {
            Remove-Item -Force -LiteralPath $auditor
            Write-Host "[uninstall-goal] Removed $auditor"
        }
        else {
            Write-Host "[uninstall-goal] Left $auditor in place (missing cursor-goal provenance marker; looks hand-edited or foreign)"
        }
    }

    Remove-GoalUninstallTemp -HomeDir $HomeDir
    if ($PurgeData) {
        $goalRoot = Join-Path $HomeDir ".cursor-goal"
        if (Test-Path -LiteralPath $goalRoot) {
            Remove-Item -LiteralPath $goalRoot -Recurse -Force
            Write-Host "[uninstall-goal] Purged $goalRoot"
        }
    }
    else {
        Write-Host "[uninstall-goal] Left data under ~/.cursor-goal (pass -PurgeData to remove)"
    }

    Write-Host "[uninstall-goal] Done."
    return 0
}

# Direct-invocation guard: skip when dot-sourced by Pester/tests.
$script:IsDotSourced = $MyInvocation.InvocationName -eq '.' -or $env:CURSOR_GOAL_SKIP_MAIN -eq '1'
if (-not $script:IsDotSourced) {
    exit (Invoke-GoalUninstall -PurgeData:$PurgeData)
}
