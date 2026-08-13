@echo off
cd /d "%~dp0"
where uv >nul 2>nul
if %errorlevel%==0 (
  uv run python grok_register_ttk.py
) else (
  python grok_register_ttk.py
)
if errorlevel 1 pause
