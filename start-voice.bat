@echo off
setlocal
cd /d "%~dp0"

rem Pick a Python that has the deps (WorkBuddy bundled first, else system python)
set "PY=%USERPROFILE%\.workbuddy\binaries\python\envs\default\Scripts\python.exe"
if not exist "%PY%" set "PY=python"

echo [VoicePilot] python: %PY%
echo [VoicePilot] starting voice assistant (mic + speaker)...
echo [VoicePilot] close this window or press Ctrl+C to stop.
echo.

"%PY%" -u voice_assistant.py %*
echo.
echo [VoicePilot] stopped.
pause
