@echo off
rem YUZU Creator Studio updater for Windows: updates the studio and the installed engines in one go.
rem   .\update.bat               update the studio and every installed engine (fast-forward only; local changes are kept)
rem   .\update.bat --check       only look whether updates exist (changes nothing; the studio may keep running)
rem   .\update.bat --only h3     only the given targets (studio,h3,h3image,ace)
rem   .\update.bat --no-pause    do not wait for a key at the end (for scripts; a double-clicked window would close at once)
rem Stop the studio first. What happened is also appended to logs\update.log. The work itself is scripts\update.py.
rem
rem ASCII only and no chcp, for the same reason as setup.bat (Japanese text is printed by scripts\update.py).
rem
rem Everything from the start of the update to the end of this file is ONE parenthesized block that ends with exit /b.
rem cmd reads a .bat file again from disk before each command, but it reads a whole ( ) block before running it. The update
rem can replace this very file (git pull of the studio); with the block, cmd never goes back to the changed file.
rem That is also why there are no labels and no call inside the block (both make cmd read the file again).
setlocal
cd /d "%~dp0"
set "YCS_PAUSE=1"
for %%A in (%*) do if /i "%%~A"=="--no-pause" set "YCS_PAUSE=0"
rem Delayed expansion (for the exit code inside the block) is switched on only after cd, so a ! in the folder name is harmless.
setlocal EnableDelayedExpansion
(
  if exist ".venv\Scripts\python.exe" (
    .venv\Scripts\python.exe scripts\update.py %*
    set "YCS_RC=!ERRORLEVEL!"
  ) else (
    powershell -NoProfile -ExecutionPolicy Bypass -File "scripts\setup_notice.ps1" update_no_venv
    if errorlevel 1 echo The studio environment .venv was not found. Run setup.bat first.
    set "YCS_RC=1"
  )
  if "%YCS_PAUSE%"=="1" pause
  exit /b !YCS_RC!
)
