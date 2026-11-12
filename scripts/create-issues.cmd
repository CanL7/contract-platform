@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0.."

if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" scripts\create_issues.py %*
) else (
  py -3.14 scripts\create_issues.py %*
)

echo.
pause
