@echo off
call "%~dp0run_code_analyzer.bat" ruff_fixer.py
exit /b %ERRORLEVEL%
