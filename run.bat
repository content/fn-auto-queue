@echo off
setlocal
title fn-auto-queue

rem ============================================================
rem  fn-auto-queue launcher
rem   1. Auto-update from GitHub (fast-forward only)
rem   2. Find Python 3.10+, create .venv if missing or broken
rem   3. Install requirements when requirements.txt changed
rem   4. Start auto_queue.py; when it exits with code 3 (update found
rem      on GitHub while running) go back to step 1
rem
rem  Usage: run.bat [--no-update]
rem ============================================================

set "REPO_URL=https://github.com/content/fn-auto-queue.git"
set "BRANCH=main"

rem git pull may rewrite this file while cmd is still reading it, which
rem breaks the running script. So run from a temp copy instead.
if /i "%~1"=="__child__" goto :child
copy /y "%~f0" "%TEMP%\fn-auto-queue-run.bat" >nul 2>&1 || goto :inplace
"%TEMP%\fn-auto-queue-run.bat" __child__ "%~dp0" %*

:inplace
set "ROOT=%~dp0"
set "ARG=%~1"
set "NO_UPDATE=1"
echo [UPDATE] Could not copy launcher to TEMP, auto-update skipped.
goto :start

:child
set "ROOT=%~2"
set "ARG=%~3"

:start
cd /d "%ROOT%" || goto :fail_root
if /i "%ARG%"=="--no-update" set "NO_UPDATE=1"

rem ------------------------------------------------------------
rem  1. Auto-update
rem ------------------------------------------------------------
if defined NO_UPDATE goto :python

where git >nul 2>&1
if errorlevel 1 (
    echo [UPDATE] git not found, auto-update skipped.
    echo [UPDATE] Install Git for Windows to enable it: winget install Git.Git
    goto :python
)
rem Let the bot check GitHub while running and exit with code 3 on an update.
set "FNQ_AUTO_UPDATE=1"

if not exist ".git" goto :update_init

for /f "delims=" %%b in ('git rev-parse --abbrev-ref HEAD 2^>nul') do set "CUR_BRANCH=%%b"
if /i not "%CUR_BRANCH%"=="%BRANCH%" (
    echo [UPDATE] On branch "%CUR_BRANCH%", not "%BRANCH%". Auto-update skipped.
    goto :python
)

git diff --quiet HEAD -- >nul 2>&1
if errorlevel 1 (
    echo [UPDATE] Local changes found, auto-update skipped. Commit or stash them to update.
    goto :python
)

echo [UPDATE] Checking for updates...
git fetch -q origin %BRANCH%
if errorlevel 1 (
    echo [UPDATE] Fetch failed - offline? Starting current version.
    goto :python
)

for /f "delims=" %%h in ('git rev-parse HEAD') do set "OLD_HEAD=%%h"
git merge -q --ff-only origin/%BRANCH% >nul 2>&1
if errorlevel 1 (
    echo [UPDATE] Local branch has commits not on GitHub, cannot fast-forward. Starting current version.
    goto :python
)
for /f "delims=" %%h in ('git rev-parse HEAD') do set "NEW_HEAD=%%h"

if "%OLD_HEAD%"=="%NEW_HEAD%" (
    echo [UPDATE] Already up to date.
) else (
    echo [UPDATE] Updated to latest version:
    git --no-pager log --oneline %OLD_HEAD%..%NEW_HEAD%
)
goto :python

:update_init
rem Folder came from a ZIP download: turn it into a clone so updates work.
echo [UPDATE] No git repository here, linking folder to %REPO_URL% ...
git init -q || goto :update_init_fail
git remote add origin "%REPO_URL%" >nul 2>&1
git fetch -q origin %BRANCH% || goto :update_init_fail
git checkout -q -f -B %BRANCH% --track origin/%BRANCH% || goto :update_init_fail
echo [UPDATE] Folder linked to GitHub, now on latest version.
goto :python

:update_init_fail
echo [UPDATE] Could not link folder to GitHub. Starting current version.
goto :python

rem ------------------------------------------------------------
rem  2. Python + virtual environment
rem ------------------------------------------------------------
:python
if not exist ".venv\Scripts\python.exe" goto :find_python
".venv\Scripts\python.exe" -c "import sys" >nul 2>&1
if not errorlevel 1 goto :requirements
echo [SETUP] Existing .venv is broken, recreating...
rmdir /s /q ".venv"

:find_python
set "PY="
py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if not errorlevel 1 set "PY=py -3"
if defined PY goto :make_venv
python -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if not errorlevel 1 set "PY=python"
if defined PY goto :make_venv

echo [ERROR] Python 3.10 or newer not found.
echo [ERROR] Install it from https://www.python.org/downloads/ or run: winget install Python.Python.3.12
goto :fail

:make_venv
echo [SETUP] Creating virtual environment in .venv ...
%PY% -m venv .venv
if errorlevel 1 (
    echo [ERROR] Could not create virtual environment.
    goto :fail
)

rem ------------------------------------------------------------
rem  3. Requirements (reinstall only when requirements.txt changed)
rem ------------------------------------------------------------
:requirements
fc /b "requirements.txt" ".venv\.requirements.installed" >nul 2>&1
if not errorlevel 1 goto :run

echo [SETUP] Installing requirements...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q --upgrade pip
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 (
    echo [ERROR] Requirement install failed.
    goto :fail
)
copy /y "requirements.txt" ".venv\.requirements.installed" >nul
echo [SETUP] Requirements installed.

rem ------------------------------------------------------------
rem  4. Run
rem ------------------------------------------------------------
:run
echo.
".venv\Scripts\python.exe" auto_queue.py %RESUME%
set "RC=%ERRORLEVEL%"
rem Exit code 3: the bot found an update on GitHub while running. Pull it
rem (step 1), install changed requirements and start again with the saved target.
if "%RC%"=="3" (
    echo.
    echo [UPDATE] New version on GitHub, updating and restarting...
    set "RESUME=--resume"
    goto :start
)
if not "%RC%"=="0" (
    echo.
    echo [ERROR] auto_queue.py exited with code %RC%.
    pause
)
exit /b %RC%

:fail_root
echo [ERROR] Cannot enter folder "%ROOT%".

:fail
echo.
pause
exit /b 1
