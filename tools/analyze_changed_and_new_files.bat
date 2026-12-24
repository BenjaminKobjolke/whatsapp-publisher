@echo off
call "%~dp0run_code_analyzer.bat" main.py --only-changed --verbosity minimal --output "code_analysis_results" --fail-on-warnings
exit /b %ERRORLEVEL%
