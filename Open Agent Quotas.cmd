@echo off
where.exe pythonw.exe >nul 2>nul
if errorlevel 1 (
    python.exe "%~dp0quota_widget.py"
) else (
    start "" /D "%~dp0." pythonw.exe "%~dp0quota_widget.py"
)
