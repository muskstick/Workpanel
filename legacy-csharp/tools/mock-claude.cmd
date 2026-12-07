@echo off
rem Stand-in for the official claude program, used only by tools\uitest.ps1.
python "%~dp0mock_claude.py" %*
