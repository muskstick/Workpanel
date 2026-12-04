@echo off
rem Opens the Python version of Workpanel. Code changes under py\wp take effect while it runs (no restart).
rem The UI library (PySide6) lives in %USERPROFILE%\.workpanel\py-packages; py\main.py adds it by itself.
where pythonw >nul 2>nul
if %errorlevel%==0 (
  start "" pythonw "%~dp0py\main.py"
) else (
  start "" pyw -3 "%~dp0py\main.py"
)
