# install-goal.ps1 - Install /cursor-goal Python harness for Cursor on Windows
#
# Usage (from a full clone or a GitHub source archive for a tagged release):
#   powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\install-goal.ps1
#
# Prefer this script on native Windows Cursor (writes stop_hook.cmd).
# Do not use install-goal.sh from Git Bash against Windows Cursor.

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$script:HookMarker = "cursor_goal_stop_hook"

function Write-GoalInfo {
    [CmdletBinding()]
    param([Parameter(Mandatory = $true)][string]$Message)
    Write-Host "[install-goal] $Message" -ForegroundColor Green
}

function Write-GoalWarn {
    [CmdletBinding()]
    param([Parameter(Mandatory = $true)][string]$Message)
    Write-Host "[install-goal] $Message" -ForegroundColor Yellow
}

function Write-GoalErr {
    [CmdletBinding()]
    param([Parameter(Mandatory = $true)][string]$Message)
    Write-Host "[install-goal] $Message" -ForegroundColor Red
}

function Get-GoalInstallHoldDuration {
    [CmdletBinding()]
    [OutputType([int])]
    param()
    return 10
}

function Test-GoalInstallShouldHold {
    <#
    .SYNOPSIS
    Hold a double-clicked console open. Skip in CI, when asked, and when non-interactive.
    #>
    [CmdletBinding()]
    [OutputType([bool])]
    param()
    if ($env:CURSOR_GOAL_NO_HOLD -eq '1') { return $false }
    if ($env:CI -eq 'true') { return $false }
    foreach ($arg in @([Environment]::GetCommandLineArgs())) {
        if ($arg -eq '-NonInteractive' -or $arg -eq '-noninteractive') { return $false }
    }
    if (-not [Environment]::UserInteractive) { return $false }
    return $true
}

function Wait-GoalInstallExit {
    [CmdletBinding()]
    param()
    $seconds = Get-GoalInstallHoldDuration
    Write-GoalInfo ("Waiting {0} seconds before exit so this window stays readable." -f $seconds)
    Start-Sleep -Seconds $seconds
}

function New-GoalDirectory {
    <#
    .SYNOPSIS
    Create a directory without wildcard expansion.

    Windows PowerShell 5.1 New-Item has no -LiteralPath parameter.
    #>
    [CmdletBinding(SupportsShouldProcess = $true)]
    param([Parameter(Mandatory = $true)][string]$Path)
    if ($PSCmdlet.ShouldProcess($Path, "Create directory")) {
        [void][System.IO.Directory]::CreateDirectory($Path)
    }
}

function Get-GoalPsLiteral {
    [CmdletBinding()]
    [OutputType([string])]
    param([Parameter(Mandatory = $true)][string]$Value)
    return "'" + ($Value.Replace("'", "''")) + "'"
}

function Write-Utf8NoBomFile {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$Content
    )
    if ($Path -like "*.cmd") {
        $Content = ($Content -replace "`r`n", "`n") -replace "`n", "`r`n"
    }
    $utf8 = New-Object System.Text.UTF8Encoding $false
    [System.IO.File]::WriteAllText($Path, $Content, $utf8)
}

function Find-GoalPython {
    [CmdletBinding()]
    [OutputType([hashtable])]
    param()
    $candidates = @(
        @{ File = "py"; Args = @("-3") },
        @{ File = "python"; Args = @() },
        @{ File = "python3"; Args = @() }
    )
    foreach ($c in $candidates) {
        $cmd = Get-Command $c.File -ErrorAction SilentlyContinue
        if (-not $cmd) { continue }
        try {
            $versionArgs = $c.Args + @(
                "-c",
                "import sys; print('%d.%d' % sys.version_info[:2]); print(sys.executable); raise SystemExit(0 if sys.version_info >= (3, 11) else 1)"
            )
            $out = @(& $c.File @versionArgs 2>$null)
            if ($LASTEXITCODE -eq 0 -and $out.Count -ge 2) {
                $version = [string]$out[0]
                $absolute = [string]$out[-1]
                if (-not [string]::IsNullOrWhiteSpace($absolute)) {
                    return @{
                        Exe        = $absolute.Trim()
                        PrefixArgs = @()
                        Version    = $version.Trim()
                    }
                }
            }
        }
        catch {
            continue
        }
    }
    return $null
}

function Format-GoalHookToken {
    <#
    .SYNOPSIS
    Quote a hooks.json command token when it contains cmd metacharacters.
    #>
    [CmdletBinding()]
    [OutputType([string])]
    param([Parameter(Mandatory = $true)][string]$Token)
    if ($Token -match '[\s&|<>^();,!%]') {
        return '"' + $Token + '"'
    }
    return $Token
}

function Test-GoalBakedText {
    <#
    .SYNOPSIS
    Reject quotes and newlines before a path is written into a .cmd file.
    #>
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)][string]$Value,
        [Parameter(Mandatory = $true)][string]$Label
    )
    $quote = [char]34
    $cr = [char]13
    $lf = [char]10
    if ($Value.Contains($quote) -or $Value.Contains($cr) -or $Value.Contains($lf)) {
        throw "Refusing to bake ${Label}: contains a quote, CR, or LF."
    }
}

function ConvertTo-GoalBakedText {
    <#
    .SYNOPSIS
    Escape percent signs so cmd.exe does not expand them inside a baked path.
    #>
    [CmdletBinding()]
    [OutputType([string])]
    param(
        [Parameter(Mandatory = $true)][string]$Value,
        [Parameter(Mandatory = $true)][string]$Label
    )
    Test-GoalBakedText -Value $Value -Label $Label
    return $Value.Replace('%', '%%')
}

function Get-GoalBakedPrefixPart {
    [CmdletBinding()]
    [OutputType([string])]
    param([string[]]$Prefix)
    if ($null -eq $Prefix -or $Prefix.Count -eq 0) { return '' }
    $tokens = foreach ($arg in $Prefix) {
        $baked = ConvertTo-GoalBakedText -Value $arg -Label 'prefix argument'
        Format-GoalHookToken -Token $baked
    }
    return (($tokens -join ' ') + ' ')
}

function Get-GoalHookCommand {
    [CmdletBinding()]
    [OutputType([string])]
    param(
        [Parameter(Mandatory = $true)][hashtable]$Python,
        [Parameter(Mandatory = $true)][string]$StopScript
    )
    # Prefer the .cmd launcher so Cursor's PowerShell bootstrap execs cmd.exe,
    # shrinking stdout capture races on Windows.
    $cmdPath = [IO.Path]::ChangeExtension($StopScript, '.cmd')
    if (Test-Path -LiteralPath $cmdPath) {
        return (Format-GoalHookToken -Token $cmdPath)
    }
    $parts = @($Python.Exe) + @($Python.PrefixArgs) + @("-u", $StopScript)
    return (($parts | ForEach-Object { Format-GoalHookToken -Token ([string]$_) }) -join " ")
}

function Write-GoalStopHookCmd {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)][hashtable]$Python,
        [Parameter(Mandatory = $true)][string]$StopScriptPy,
        [Parameter(Mandatory = $true)][string]$StopScriptCmd
    )
    $pyExe = ConvertTo-GoalBakedText -Value $Python.Exe -Label 'Python executable'
    $stopPy = ConvertTo-GoalBakedText -Value $StopScriptPy -Label 'stop_hook.py'
    $prefixPart = Get-GoalBakedPrefixPart -Prefix @($Python.PrefixArgs)
    # Classic bake: absolute interpreter + marketplace-parity CGP absolute/3.11/metachar gates.
    # Backticks keep $env:CURSOR_GOAL_PYTHON literal inside this expandable here-string.
    $content = @"
@echo off
setlocal EnableExtensions
set PYTHONUNBUFFERED=1
if defined CURSOR_GOAL_PYTHON goto :use_cgp
"$pyExe" $prefixPart-u "$stopPy"
exit /b %ERRORLEVEL%

:use_cgp
setlocal DisableDelayedExpansion
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -Command "`$p=`$env:CURSOR_GOAL_PYTHON; `$bad=@([char]34,'&','|','<','>','^','%%','!','(',')',';',[char]10,[char]13); if ([string]::IsNullOrWhiteSpace(`$p)) { exit 3 }; foreach (`$c in `$bad) { if (`$p.Contains([string]`$c)) { exit 3 } }; if (-not [IO.Path]::IsPathRooted(`$p)) { exit 4 }; if (-not (Test-Path -LiteralPath `$p -PathType Leaf)) { exit 5 }; exit 0"
if errorlevel 5 goto :cgp_missing
if errorlevel 4 goto :cgp_abs
if errorlevel 3 goto :cgp_bad
if errorlevel 1 goto :cgp_bad
setlocal EnableDelayedExpansion
set "CGP=!CURSOR_GOAL_PYTHON!"
"!CGP!" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>&1
if errorlevel 1 goto :cgp_old
"!CGP!" -u "$StopScriptPy"
set "RC=!ERRORLEVEL!"
exit /b !RC!
:cgp_bad
echo [cursor-goal] CURSOR_GOAL_PYTHON contains unsafe cmd metacharacters >&2
exit /b 1
:cgp_abs
echo [cursor-goal] CURSOR_GOAL_PYTHON must be an absolute path >&2
exit /b 1
:cgp_missing
echo [cursor-goal] CURSOR_GOAL_PYTHON does not exist >&2
exit /b 1
:cgp_old
echo [cursor-goal] CURSOR_GOAL_PYTHON is not Python 3.11+ >&2
exit /b 1
"@
    Write-Utf8NoBomFile -Path $StopScriptCmd -Content $content
}

function Write-GoalWakeLoopCmd {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)][hashtable]$Python,
        [Parameter(Mandatory = $true)][string]$RunGoalPy,
        [Parameter(Mandatory = $true)][string]$WakeLoopCmd
    )
    $pyExe = ConvertTo-GoalBakedText -Value $Python.Exe -Label 'Python executable'
    $runPy = ConvertTo-GoalBakedText -Value $RunGoalPy -Label 'run_goal.py'
    $prefixPart = Get-GoalBakedPrefixPart -Prefix @($Python.PrefixArgs)
    # Backticks keep $env:CURSOR_GOAL_PYTHON literal inside this expandable here-string.
    $content = @"
@echo off
REM Classic Windows install: absolute interpreter baked by install-goal.ps1.
REM Prefer CURSOR_GOAL_PYTHON when set (absolute 3.11+), else baked path.
setlocal EnableExtensions
set PYTHONUNBUFFERED=1
if defined CURSOR_GOAL_PYTHON goto :use_cgp
"$pyExe" $prefixPart-u "$runPy" wake loop %*
exit /b %ERRORLEVEL%

:use_cgp
setlocal DisableDelayedExpansion
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -Command "`$p=`$env:CURSOR_GOAL_PYTHON; `$bad=@([char]34,'&','|','<','>','^','%%','!','(',')',';',[char]10,[char]13); if ([string]::IsNullOrWhiteSpace(`$p)) { exit 3 }; foreach (`$c in `$bad) { if (`$p.Contains([string]`$c)) { exit 3 } }; if (-not [IO.Path]::IsPathRooted(`$p)) { exit 4 }; if (-not (Test-Path -LiteralPath `$p -PathType Leaf)) { exit 5 }; exit 0"
if errorlevel 5 goto :cgp_missing
if errorlevel 4 goto :cgp_abs
if errorlevel 3 goto :cgp_bad
if errorlevel 1 goto :cgp_bad
setlocal EnableDelayedExpansion
set "CGP=!CURSOR_GOAL_PYTHON!"
"!CGP!" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>&1
if errorlevel 1 goto :cgp_old
"!CGP!" -u "$RunGoalPy" wake loop %*
set "RC=!ERRORLEVEL!"
exit /b !RC!
:cgp_bad
echo [cursor-goal] CURSOR_GOAL_PYTHON contains unsafe cmd metacharacters >&2
exit /b 1
:cgp_abs
echo [cursor-goal] CURSOR_GOAL_PYTHON must be an absolute path >&2
exit /b 1
:cgp_missing
echo [cursor-goal] CURSOR_GOAL_PYTHON does not exist >&2
exit /b 1
:cgp_old
echo [cursor-goal] CURSOR_GOAL_PYTHON is not Python 3.11+ >&2
exit /b 1
"@
    Write-Utf8NoBomFile -Path $WakeLoopCmd -Content $content
}

function Merge-GoalStopHook {
    <#
    .SYNOPSIS
    Legacy PowerShell hooks merge (kept for Pester unit tests).

    Install/uninstall production paths use Python cursor_goal.hooks_config via
    Invoke-GoalHooksConfigMerge so Windows and Unix stay in sync.
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory = $true)]$Data,
        [Parameter(Mandatory = $true)][string]$HookCommand,
        [Parameter(Mandatory = $true)][string]$Marker
    )
    $hasHooks = $null -ne ($Data.PSObject.Properties['hooks']) -and $null -ne $Data.hooks
    if (-not $hasHooks) {
        $Data | Add-Member -NotePropertyName hooks -NotePropertyValue ([pscustomobject]@{}) -Force
    }
    $hasStop = $null -ne ($Data.hooks.PSObject.Properties['stop']) -and $null -ne $Data.hooks.stop
    if (-not $hasStop) {
        $Data.hooks | Add-Member -NotePropertyName stop -NotePropertyValue @() -Force
    }

    $hookEntry = [ordered]@{
        command      = $HookCommand
        loop_limit   = $null
        timeout      = 30
        _cursor_goal = $Marker
    }

    $filtered = @()
    foreach ($item in @($Data.hooks.stop)) {
        $keep = $true
        $itemMarker = $null
        if ($null -ne ($item.PSObject.Properties['_cursor_goal'])) {
            $itemMarker = $item._cursor_goal
        }
        if ($itemMarker -eq $Marker) { $keep = $false }
        if ($keep) { $filtered += $item }
    }
    $filtered += [pscustomobject]$hookEntry
    $Data.hooks.stop = $filtered
    $hasVersion = $null -ne ($Data.PSObject.Properties['version']) -and $null -ne $Data.version
    if (-not $hasVersion) {
        $Data | Add-Member -NotePropertyName version -NotePropertyValue 1 -Force
    }
    return $Data
}

function Invoke-GoalHooksConfigMerge {
    [CmdletBinding()]
    [OutputType([int])]
    param(
        [Parameter(Mandatory = $true)][hashtable]$Python,
        [Parameter(Mandatory = $true)][string]$InstallDir,
        [Parameter(Mandatory = $true)][string]$HooksFile,
        [Parameter(Mandatory = $true)][string]$HookCommand
    )
    # Prefer install-dir private temp over shared %TEMP% (local TOCTOU class).
    $tmpDir = Join-Path $InstallDir "scripts\.tmp"
    New-GoalDirectory -Path $tmpDir | Out-Null
    $tmpPy = Join-Path $tmpDir ("cg-hooks-" + [guid]::NewGuid().ToString('N') + ".py")
    # Single-quoted here-string: no PowerShell expansion of Python source.
    $script = @'
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from cursor_goal.hooks_config import merge_hooks_at_path
# Same launcher command for both events: cmd_stop() dispatches on payload
# shape (subagentStop payloads carry "subagent_type"), scoped further by the
# installed hooks.json "matcher": "goal-evaluator" / "goal-auditor".
merge_hooks_at_path(Path(sys.argv[2]), sys.argv[3], subagent_stop_command=sys.argv[3])
print("merged")
'@
    try {
        Write-Utf8NoBomFile -Path $tmpPy -Content $script
        # With $ErrorActionPreference = 'Stop' (set at the top of this script),
        # merging a native command's stderr via 2>&1 turns any stderr line into a
        # terminating exception the instant it reaches the pipeline - before
        # $LASTEXITCODE can be inspected below. Locally downgrade to 'Continue' so
        # stderr flows through as plain text instead.
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        try {
            $null = & $Python.Exe @($Python.PrefixArgs) $tmpPy $InstallDir $HooksFile $HookCommand 2>&1
        }
        finally {
            $ErrorActionPreference = $prevEap
        }
        return [int]$LASTEXITCODE
    }
    finally {
        Remove-Item -LiteralPath $tmpPy -Force -ErrorAction SilentlyContinue
    }
}

function Protect-GoalDataDirAcl {
    <#
    .SYNOPSIS
    Harden ~/.cursor-goal/data ACL at install time (parity with Unix chmod 700).

    Uses *PackageRoot* (repo src or installed skill) for imports and *TmpDir*
    for the helper script so ACL can run before the skill tree is copied.
    #>
    [CmdletBinding()]
    [OutputType([int])]
    param(
        [Parameter(Mandatory = $true)][hashtable]$Python,
        [Parameter(Mandatory = $true)][string]$PackageRoot,
        [Parameter(Mandatory = $true)][string]$TmpDir,
        [Parameter(Mandatory = $true)][string]$DataDir
    )
    New-GoalDirectory -Path $TmpDir | Out-Null
    $tmpPy = Join-Path $TmpDir ("cg-acl-" + [guid]::NewGuid().ToString('N') + ".py")
    $script = @'
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from cursor_goal.win_acl import failure_reason, harden_windows_acl
path = Path(sys.argv[2])
ok = harden_windows_acl(path)
reason = failure_reason(path)
if not ok or reason:
    detail = reason or "harden_windows_acl returned False"
    print(f"ACL harden failed: {detail}", file=sys.stderr)
    raise SystemExit(1)
print("hardened")
'@
    try {
        Write-Utf8NoBomFile -Path $tmpPy -Content $script
        # See the comment in Invoke-GoalHooksConfigMerge: 2>&1 under
        # $ErrorActionPreference = 'Stop' throws before $LASTEXITCODE can be read.
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        try {
            $null = & $Python.Exe @($Python.PrefixArgs) $tmpPy $PackageRoot $DataDir 2>&1
        }
        finally {
            $ErrorActionPreference = $prevEap
        }
        if ($LASTEXITCODE -ne 0) {
            Write-GoalErr ("Failed to harden data dir ACL (exit {0}): {1}" -f $LASTEXITCODE, $DataDir)
            return 1
        }
        Write-GoalInfo "Hardened data dir ACL: $DataDir"
        return 0
    }
    catch {
        Write-GoalErr ("Failed to harden data dir ACL: {0}" -f $_)
        return 1
    }
    finally {
        Remove-Item -LiteralPath $tmpPy -Force -ErrorAction SilentlyContinue
    }
}

function Invoke-GoalInstallBackup {
    <#
    .SYNOPSIS
    Snapshot / prune / restore skill backups via cursor_goal.install_backup.
    #>
    [CmdletBinding()]
    [OutputType([int])]
    param(
        [Parameter(Mandatory = $true)][hashtable]$Python,
        [Parameter(Mandatory = $true)][string]$PackageRoot,
        [Parameter(Mandatory = $true)][string]$HomeDir,
        [Parameter(Mandatory = $true)][string]$Action,
        [string]$Manifest = "",
        [Parameter(Mandatory = $true)][string]$TmpDir,
        [string]$StdoutPath = ""
    )
    New-GoalDirectory -Path $TmpDir | Out-Null
    $tmpPy = Join-Path $TmpDir ("cg-bak-" + [guid]::NewGuid().ToString('N') + ".py")
    $script = @'
import sys
sys.path.insert(0, sys.argv[1])
from cursor_goal.install_backup import main
argv = ["--home", sys.argv[2], sys.argv[3]]
if len(sys.argv) > 4 and sys.argv[4]:
    argv.extend(["--manifest", sys.argv[4]])
raise SystemExit(main(argv))
'@
    try {
        Write-Utf8NoBomFile -Path $tmpPy -Content $script
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        try {
            # Do not use PowerShell ``1>`` redirects: they write UTF-16 and
            # json.loads(utf-8) then fails, so hook-merge rollback cannot restore.
            $output = & $Python.Exe @($Python.PrefixArgs) $tmpPy $PackageRoot $HomeDir $Action $Manifest
            $code = $LASTEXITCODE
            if ($StdoutPath) {
                $text = if ($null -eq $output) {
                    ''
                }
                elseif ($output -is [System.Array]) {
                    ($output | ForEach-Object { "$_" }) -join "`n"
                }
                else {
                    [string]$output
                }
                if ($text.Trim()) {
                    Write-Utf8NoBomFile -Path $StdoutPath -Content ($text.TrimEnd() + "`n")
                }
            }
            return $code
        }
        finally {
            $ErrorActionPreference = $prevEap
        }
    }
    finally {
        Remove-Item -LiteralPath $tmpPy -Force -ErrorAction SilentlyContinue
    }
}

function Clear-GoalInstallTemp {
    <#
    .SYNOPSIS
    Remove installer helper files left under the skill scripts\.tmp directory.
    #>
    [CmdletBinding()]
    param([Parameter(Mandatory = $true)][string]$InstallDir)
    $tmpDir = Join-Path $InstallDir "scripts\.tmp"
    if (-not (Test-Path -LiteralPath $tmpDir)) { return }
    Get-ChildItem -LiteralPath $tmpDir -Force -ErrorAction SilentlyContinue | ForEach-Object {
        Remove-Item -LiteralPath $_.FullName -Recurse -Force -ErrorAction SilentlyContinue
    }
}

function Invoke-GoalInstall {
    [CmdletBinding()]
    [OutputType([int])]
    param(
        [string]$HomeDir = $HOME,
        [string]$RepoRoot = "",
        [hashtable]$Python = $null
    )

    if (-not $RepoRoot) {
        $scriptDir = Split-Path -Parent $PSCommandPath
        if (-not $scriptDir) {
            $scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
        }
        $RepoRoot = (Resolve-Path -LiteralPath (Join-Path $scriptDir "..")).Path
    }

    $installDir = Join-Path $HomeDir ".cursor\skills\cursor-goal"
    $agentsDir = Join-Path $HomeDir ".cursor\agents"
    $dataDir = Join-Path $HomeDir ".cursor-goal\data"
    $hooksFile = Join-Path $HomeDir ".cursor\hooks.json"

    Write-Host ""
    Write-Host "================================" -ForegroundColor Blue
    Write-Host " Installing /cursor-goal skill" -ForegroundColor Blue
    Write-Host " Python harness for Cursor" -ForegroundColor Blue
    Write-Host "================================" -ForegroundColor Blue
    Write-Host ""

    if (-not $Python) {
        $Python = Find-GoalPython
    }
    if (-not $Python) {
        Write-GoalErr "Python 3.11+ is required (py -3, python, or python3)."
        Write-GoalErr "Install from https://www.python.org/downloads/ then re-run."
        return 1
    }
    Write-GoalInfo ("Using interpreter: {0} ({1})" -f $Python.Exe, $Python.Version)

    $sourcePkg = Join-Path $RepoRoot "src\cursor_goal"
    $sourceSkill = Join-Path $RepoRoot ".cursor\skills\cursor-goal"
    $sourceAgent = Join-Path $RepoRoot ".cursor\agents\goalKeeper.md"
    $sourceEvaluator = Join-Path $RepoRoot ".cursor\agents\goal-evaluator.md"
    $sourceAuditor = Join-Path $RepoRoot ".cursor\agents\goal-auditor.md"

    if (-not (Test-Path -LiteralPath (Join-Path $sourcePkg "__init__.py"))) {
        Write-GoalErr "Package not found: $sourcePkg"
        Write-GoalErr "Run from a full cursor-goal clone or release tarball (not a lone download of this script)."
        return 1
    }
    if (-not (Test-Path -LiteralPath (Join-Path $sourceSkill "SKILL.md"))) {
        Write-GoalErr "SKILL.md not found under $sourceSkill"
        return 1
    }
    if (-not (Test-Path -LiteralPath (Join-Path $sourceSkill "references") -PathType Container)) {
        Write-GoalErr "references/ not found under $sourceSkill"
        return 1
    }
    if (-not (Test-Path -LiteralPath $sourceAgent)) {
        Write-GoalErr "Required agent not found: $sourceAgent"
        return 1
    }
    if (-not (Test-Path -LiteralPath $sourceEvaluator)) {
        Write-GoalErr "Required agent not found: $sourceEvaluator"
        return 1
    }
    if (-not (Test-Path -LiteralPath $sourceAuditor)) {
        Write-GoalErr "Required agent not found: $sourceAuditor"
        return 1
    }

    try {
    New-GoalDirectory -Path (Join-Path $installDir "scripts") | Out-Null
    New-GoalDirectory -Path $agentsDir | Out-Null
    New-GoalDirectory -Path $dataDir | Out-Null

    # Fail early: harden data-dir ACL before mutating the skill tree (no rollback).
    $aclTmp = Join-Path $installDir "scripts\.tmp"
    $aclCode = Protect-GoalDataDirAcl -Python $Python -PackageRoot (Join-Path $RepoRoot "src") -TmpDir $aclTmp -DataDir $dataDir
    if ($aclCode -ne 0) {
        Write-GoalErr "Install aborted: data directory ACL harden failed (skill tree not modified)."
        return 1
    }

    $targetPkg = Join-Path $installDir "cursor_goal"
    $packageRoot = Join-Path $RepoRoot "src"
    $backupTmp = Join-Path $installDir "scripts\.tmp"
    New-GoalDirectory -Path $backupTmp | Out-Null
    $backupRoot = Join-Path $HomeDir ".cursor-goal\backups"
    New-GoalDirectory -Path $backupRoot | Out-Null
    $manifestPath = Join-Path $backupRoot ".last-install-manifest.json"
    $bakCode = Invoke-GoalInstallBackup -Python $Python -PackageRoot $packageRoot -HomeDir $HomeDir -Action "backup-before" -Manifest $manifestPath -TmpDir $backupTmp -StdoutPath $manifestPath
    if ($bakCode -ne 0) {
        Write-GoalErr "Failed to snapshot previous skill/agents/hooks for rollback."
        return 1
    }
    Write-GoalInfo "Wrote install backup manifest $manifestPath"

    if (Test-Path -LiteralPath $targetPkg) { Remove-Item -LiteralPath $targetPkg -Recurse -Force }
    Copy-Item -LiteralPath $sourcePkg -Destination $targetPkg -Recurse
    Get-ChildItem -LiteralPath $targetPkg -Recurse -Directory -Filter "__pycache__" -ErrorAction SilentlyContinue |
        ForEach-Object { Remove-Item -LiteralPath $_.FullName -Recurse -Force -ErrorAction SilentlyContinue }
    Copy-Item -LiteralPath (Join-Path $sourceSkill "SKILL.md") -Destination (Join-Path $installDir "SKILL.md") -Force
    $destRefs = Join-Path $installDir "references"
    if (Test-Path -LiteralPath $destRefs) {
        Remove-Item -LiteralPath $destRefs -Recurse -Force
    }
    Copy-Item -LiteralPath (Join-Path $sourceSkill "references") -Destination $destRefs -Recurse -Force
    Copy-Item -LiteralPath (Join-Path $sourceSkill "scripts\stop_hook.py") -Destination (Join-Path $installDir "scripts\stop_hook.py") -Force
    Copy-Item -LiteralPath (Join-Path $sourceSkill "scripts\run_goal.py") -Destination (Join-Path $installDir "scripts\run_goal.py") -Force
    if (Test-Path -LiteralPath (Join-Path $sourceSkill "scripts\wake_loop.sh")) {
        Copy-Item -LiteralPath (Join-Path $sourceSkill "scripts\wake_loop.sh") -Destination (Join-Path $installDir "scripts\wake_loop.sh") -Force
    }

    $stopScript = Join-Path $installDir "scripts\stop_hook.py"
    $stopCmd = Join-Path $installDir "scripts\stop_hook.cmd"
    Write-GoalStopHookCmd -Python $Python -StopScriptPy $stopScript -StopScriptCmd $stopCmd
    $runGoal = Join-Path $installDir "scripts\run_goal.py"
    $wakeCmd = Join-Path $installDir "scripts\wake_loop.cmd"
    Write-GoalWakeLoopCmd -Python $Python -RunGoalPy $runGoal -WakeLoopCmd $wakeCmd
    $hookCommand = Get-GoalHookCommand -Python $Python -StopScript $stopScript

    $tmpDir = Join-Path $installDir "scripts\.tmp"
    New-GoalDirectory -Path $tmpDir | Out-Null
    $tmpVer = Join-Path $tmpDir ("cg-ver-" + [guid]::NewGuid().ToString('N') + ".py")
    $versionCode = 1
    $versionScript = @'
import sys
from pathlib import Path
install = Path(sys.argv[1])
sys.path.insert(0, str(install))
from cursor_goal import __version__
(install / "VERSION").write_text(__version__ + "\n", encoding="utf-8")
print(__version__)
'@
    try {
        Write-Utf8NoBomFile -Path $tmpVer -Content $versionScript
        # See the comment in Invoke-GoalHooksConfigMerge: 2>&1 under
        # $ErrorActionPreference = 'Stop' throws before $LASTEXITCODE can be read.
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        try {
            $null = & $Python.Exe @($Python.PrefixArgs) $tmpVer $installDir 2>&1
            $versionCode = $LASTEXITCODE
        }
        finally {
            $ErrorActionPreference = $prevEap
        }
    }
    finally {
        Remove-Item -LiteralPath $tmpVer -Force -ErrorAction SilentlyContinue
    }
    if ($versionCode -ne 0) {
        Write-GoalErr ("Failed to write VERSION (exit {0})." -f $versionCode)
        return 1
    }

    @(
        "goal-manage.sh", "goal-stop.sh", "goal-eval.sh", "goal-parse.sh"
    ) | ForEach-Object {
        $legacy = Join-Path $installDir $_
        if (Test-Path -LiteralPath $legacy) { Remove-Item -LiteralPath $legacy -Force }
    }

    $destKeeper = Join-Path $agentsDir "goalKeeper.md"
    $destEvaluator = Join-Path $agentsDir "goal-evaluator.md"
    $destAuditor = Join-Path $agentsDir "goal-auditor.md"
    Copy-Item -LiteralPath $sourceAgent -Destination $destKeeper -Force
    Write-GoalInfo "Installed: $destKeeper"
    Copy-Item -LiteralPath $sourceEvaluator -Destination $destEvaluator -Force
    Write-GoalInfo "Installed: $destEvaluator"
    Copy-Item -LiteralPath $sourceAuditor -Destination $destAuditor -Force
    Write-GoalInfo "Installed: $destAuditor"

    New-GoalDirectory -Path (Join-Path $HomeDir ".cursor") | Out-Null

    $mergeCode = Invoke-GoalHooksConfigMerge -Python $Python -InstallDir $installDir -HooksFile $hooksFile -HookCommand $hookCommand
    if ($mergeCode -ne 0) {
        Write-GoalErr "Failed to merge stop/subagentStop hooks via hooks_config (exit $mergeCode)."
        if (Test-Path -LiteralPath $manifestPath) {
            Write-GoalWarn "Rolling back skill/agents/hooks from $manifestPath"
            $null = Invoke-GoalInstallBackup -Python $Python -PackageRoot $packageRoot -HomeDir $HomeDir -Action "restore" -Manifest $manifestPath -TmpDir $backupTmp
        }
        else {
            Write-GoalErr "Skill files were installed under $installDir (no backup manifest to restore)."
        }
        return 1
    }
    Write-GoalInfo "Merged/upgraded stop + subagentStop hooks in hooks.json"
    $pruneCode = Invoke-GoalInstallBackup -Python $Python -PackageRoot $packageRoot -HomeDir $HomeDir -Action "prune-after" -TmpDir $backupTmp
    if ($pruneCode -ne 0) {
        Write-GoalWarn "Post-install backup prune failed (install itself succeeded)."
    }

    Write-Host ""
    Write-Host "Stop hook command: $hookCommand"
    Write-GoalInfo "Running manage doctor..."
    # Pipe through Write-Host so doctor stdout does not become the function return
    # value. doctor intentionally writes "FAIL: ..." lines to stderr on failure -
    # exactly the case this block exists to handle - and merging stderr via 2>&1
    # under $ErrorActionPreference = 'Stop' would otherwise throw a terminating
    # exception before $LASTEXITCODE can be checked below. Locally downgrade to
    # 'Continue' so stderr flows through as plain text instead.
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    $prevHome = $env:HOME
    $prevProfile = $env:USERPROFILE
    try {
        # Windows expanduser("~") uses USERPROFILE, not HOME. Isolate doctor
        # to this install's HomeDir so leftover ~/.cursor/skills/goal on the
        # real profile cannot fail a fixture install.
        $env:HOME = $HomeDir
        $env:USERPROFILE = $HomeDir
        & $Python.Exe @($Python.PrefixArgs) -u (Join-Path $installDir "scripts\run_goal.py") manage doctor 2>&1 |
            ForEach-Object { Write-Host $_ }
    }
    finally {
        $ErrorActionPreference = $prevEap
        if ($null -eq $prevHome) {
            Remove-Item Env:HOME -ErrorAction SilentlyContinue
        }
        else {
            $env:HOME = $prevHome
        }
        if ($null -eq $prevProfile) {
            Remove-Item Env:USERPROFILE -ErrorAction SilentlyContinue
        }
        else {
            $env:USERPROFILE = $prevProfile
        }
    }
    if ($LASTEXITCODE -ne 0) {
        Write-GoalErr "manage doctor FAILED (exit $LASTEXITCODE) - install files were written, but the harness is not healthy."
        Write-Host "Doctor failure does not roll back (unlike a hook-merge failure)."
        Write-Host ("Fix FAIL lines above, then re-run: {0} -u {1} manage doctor" -f $Python.Exe, (Join-Path $installDir "scripts\run_goal.py"))
        Write-Host ("Or uninstall and retry: powershell -NoProfile -ExecutionPolicy Bypass -File {0}" -f (Join-Path $PSScriptRoot "uninstall-goal.ps1"))
        if (Test-Path -LiteralPath $manifestPath) {
            Write-Host ("Previous snapshot (manual restore, not automatic): {0}" -f $manifestPath)
            Write-Host (
                "  `$env:PYTHONPATH={0}; & {1} -m cursor_goal.install_backup --home {2} restore --manifest {3}" -f `
                    (Get-GoalPsLiteral $installDir),
                    (Get-GoalPsLiteral $Python.Exe),
                    (Get-GoalPsLiteral $HomeDir),
                    (Get-GoalPsLiteral $manifestPath)
            )
        }
        return 1
    }
    Write-Host ""
    Write-Host "============================================" -ForegroundColor Green
    Write-Host " /cursor-goal harness - Installed!" -ForegroundColor Green
    Write-Host "============================================" -ForegroundColor Green
    Write-Host ""
    Write-Host "Next steps:"
    Write-Host "  1) Restart Cursor (or reload hooks) so hooks.json takes effect"
    Write-Host "  2) In Cursor: /cursor-goal <verifiable condition>"
    Write-GoalInfo "Windows stop hook uses stop_hook.cmd + stdout drain delay (Cursor capture race mitigation)."
    Write-GoalInfo "If create prints GOAL_WAKE_REQUIRED (CreateGoal missing or failed), start that wake loop with notify_on_output matching ^AGENT_GOAL_WAKE FOLLOWUP_REQUIRED pursuing spawn_goal-auditor, then confirm wake status continuation_ready=true."
    Write-GoalWarn "If stop followups still drop, wake continues the goal; last-stop-response.json is always written."
    Write-GoalWarn "Re-run the installer after moving/upgrading Python (stop_hook.cmd and wake_loop.cmd bake absolute interpreter paths)."
    Write-GoalInfo "Shell validation is off by default; pass --allow-shell only when needed."
    Write-GoalInfo "Shared machine tip: keep default deny-shell, or set CURSOR_GOAL_DENY_SHELL=1."
    Write-Host ""
    return 0
    }
    finally {
        Clear-GoalInstallTemp -InstallDir $installDir
    }
}

# Direct-invocation guard: skip when dot-sourced by Pester/tests.
$script:IsDotSourced = $MyInvocation.InvocationName -eq '.' -or $env:CURSOR_GOAL_SKIP_MAIN -eq '1'
if (-not $script:IsDotSourced) {
    $installCode = 1
    try {
        $installCode = Invoke-GoalInstall
    }
    finally {
        # Skip inside the wrapper so Pester can still call Wait-GoalInstallExit directly.
        if (Test-GoalInstallShouldHold) {
            Wait-GoalInstallExit
        }
    }
    exit $installCode
}
