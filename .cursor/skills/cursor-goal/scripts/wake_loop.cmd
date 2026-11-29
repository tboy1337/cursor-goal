@echo off
REM Purpose: Launch the cursor-goal wake loop while a goal is pursuing.
REM Usage: Cursor notify_on_output runs this file. CURSOR_GOAL_PYTHON may select Python.
setlocal EnableExtensions EnableDelayedExpansion
set PYTHONUNBUFFERED=1
set "RUN_GOAL=%~dp0run_goal.py"
set "REDIR=&2"
if defined CURSOR_GOAL_PYTHON goto :use_cgp
if not defined CURSOR_GOAL_PYTHON set "CURSOR_GOAL_PYTHON="
echo [cursor-goal] WARNING: CURSOR_GOAL_PYTHON unset; using PATH Python.>%REDIR%
echo [cursor-goal] Set CURSOR_GOAL_PYTHON to an absolute 3.11+ interpreter.>%REDIR%
goto :use_path

:use_cgp
set "PS1=$p=$env:CURSOR_GOAL_PYTHON; "
set "PS1=!PS1!$bad=@([char]34,[char]38,[char](60+64),[char]60,[char]62,[char]94); "
set "PS1=!PS1!$bad+=@([char]37,[char]33,[char]40,[char]41,[char]59,[char]10,[char]13); "
set "PS1=!PS1!if ([string]::IsNullOrWhiteSpace($p)) { exit 3 }; "
set "PS1=!PS1!foreach ($c in $bad) { if ($p.Contains([string]$c)) { exit 3 } }; "
set "PS1=!PS1!if (-not [IO.Path]::IsPathRooted($p)) { exit 4 }; "
set "PS1=!PS1!if (-not (Test-Path -LiteralPath $p -PathType Leaf)) { exit 5 }; "
set "PS1=!PS1!exit 0"
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -Command "!PS1!"
if errorlevel 5 goto :cgp_missing
if errorlevel 4 goto :cgp_abs
if errorlevel 3 goto :cgp_bad
if errorlevel 1 goto :cgp_bad
set "CGP=!CURSOR_GOAL_PYTHON!"
"!CGP!" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>&1
if errorlevel 1 goto :cgp_old
"!CGP!" -u "!RUN_GOAL!" wake loop %*
set "RC=!ERRORLEVEL!"
exit /b !RC!

:cgp_bad
echo [cursor-goal] CURSOR_GOAL_PYTHON contains unsafe cmd metacharacters>%REDIR%
exit /b 1

:cgp_abs
echo [cursor-goal] CURSOR_GOAL_PYTHON must be an absolute path>%REDIR%
exit /b 1

:cgp_missing
echo [cursor-goal] CURSOR_GOAL_PYTHON does not exist>%REDIR%
exit /b 1

:cgp_old
echo [cursor-goal] CURSOR_GOAL_PYTHON is not Python 3.11+>%REDIR%
exit /b 1

:use_path
py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>&1
if errorlevel 1 goto :try_python
py -3 -u "!RUN_GOAL!" wake loop %*
exit /b

:try_python
python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>&1
if errorlevel 1 goto :try_python3
python -u "!RUN_GOAL!" wake loop %*
exit /b

:try_python3
python3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>&1
if errorlevel 1 goto :no_python
python3 -u "!RUN_GOAL!" wake loop %*
exit /b

:no_python
echo [cursor-goal] Python 3.11+ not found on PATH>%REDIR%
exit /b 1
